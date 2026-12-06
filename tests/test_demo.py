import asyncio
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from server.agent import demo_lookup, result
from server.app import app
from server.sessions import MemorySessions, append_turn, complete_lookup, new_session, save_translations


class DemoFlow(unittest.TestCase):
    def setUp(self):
        self.client = self.enterContext(TestClient(app))

    def pair(self, customer_id):
        rep_response = self.client.post("/api/calls", json={"customer_id": customer_id})
        self.assertEqual(rep_response.status_code, 201)
        rep = rep_response.json()
        response = self.client.post("/api/join", json={"code": rep["code"]})
        self.assertEqual(response.status_code, 200)
        return rep, response.json()

    def post(self, actor, text, speaker=None, identifier=None):
        return self.client.post(
            f"/api/calls/{actor['code']}/turns",
            headers={"Authorization": f"Bearer {actor['token']}"},
            json={"id": identifier or str(uuid4()), "text": text, "language": actor["language"], "speaker": speaker},
        )

    def view(self, actor):
        response = self.client.get(
            f"/api/calls/{actor['code']}", headers={"Authorization": f"Bearer {actor['token']}"},
        )
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_kannada_call_and_refund_followup(self):
        rep, customer = self.pair("QB-C101")
        self.assertTrue(self.view(rep)["customer_joined"])
        self.assertEqual(self.post(rep, "How can I help?").status_code, 200)
        self.assertEqual(self.post(customer, "ನನ್ನ ಆರ್ಡರ್ ಬಂದಿಲ್ಲ.", speaker="rep").status_code, 200)
        state = self.view(rep)
        self.assertEqual([turn["speaker"] for turn in state["turns"]], ["rep", "customer"])
        self.assertEqual(state["lookup"]["status"], "ready")
        order = next(item["data"] for item in state["lookup"]["evidence"] if item["kind"] == "order")
        self.assertEqual((order["id"], order["amount_inr"]), ("QB-1042", 349))
        self.assertIn("missing-delivery", {item["data"]["id"] for item in state["lookup"]["evidence"]})
        self.assertEqual(self.post(customer, "ನನಗೆ ಹಣ ಮರುಪಾವತಿ ಸಿಗುತ್ತದೆಯೇ?").status_code, 200)
        evidence = self.view(rep)["lookup"]
        self.assertIn("refunds", {item["data"]["id"] for item in evidence["evidence"]})
        self.assertIn("verify the missing delivery and payment", evidence["suggestion"].lower())
        customer_state = self.view(customer)
        self.assertNotIn("lookup", customer_state)
        self.assertNotIn("customer_id", customer_state)
        self.assertEqual(customer_state["turns"], self.view(rep)["turns"])
        self.assertEqual([turn["speaker"] for turn in customer_state["turns"]], ["rep", "customer", "customer"])
        self.assertEqual(customer_state["turns"][0]["text"], "How can I help?")
        self.assertIn("then submit the refund request", evidence["reply_draft"])

    def test_rep_reply_reaches_customer_without_a_new_lookup(self):
        rep, customer = self.pair("QB-C101")
        self.assertEqual(self.post(customer, "My order never arrived.").status_code, 200)
        original_lookup = self.view(rep)["lookup"]
        self.assertEqual(self.post(rep, "I’ll check the delivery record.").status_code, 200)
        rep_state, customer_state = self.view(rep), self.view(customer)
        self.assertEqual(rep_state["lookup"], original_lookup)
        self.assertEqual(rep_state["turns"], customer_state["turns"])
        self.assertEqual(customer_state["turns"][-1]["text"], "I’ll check the delivery record.")
        self.assertNotIn("lookup", customer_state)

    def case_action(self, actor, lookup, kind, order_id, verified=False):
        return self.client.post(
            f"/api/calls/{actor['code']}/actions",
            headers={"Authorization": f"Bearer {actor['token']}"},
            json={"kind": kind, "order_id": order_id, "turn_id": lookup["turn_id"],
                  "delivery_verified": verified, "payment_verified": verified},
        )

    def test_rep_offer_surfaces_refund_and_followup_reads_saved_case(self):
        rep, customer = self.pair("QB-C101")
        self.assertEqual(self.post(rep, "I will initiate a refund.").status_code, 200)
        lookup = self.view(rep)["lookup"]
        self.assertEqual(lookup["intent"], "CHECK_REFUND")
        self.assertEqual([item["kind"] for item in lookup["available_actions"]], ["refund"])
        self.assertIn("Initiate refund", lookup["suggestion"])
        self.assertIn("then submit", lookup["reply_draft"])
        self.assertEqual(self.post(customer, "When will I get it?").status_code, 200)
        lookup = self.view(rep)["lookup"]
        self.assertEqual(lookup["intent"], "REFUND_STATUS")
        self.assertIn("has not been recorded", lookup["suggestion"])
        self.assertEqual([item["kind"] for item in lookup["available_actions"]], ["refund"])
        self.assertIn("don’t have a confirmed payment date", lookup["reply_draft"])
        self.assertEqual(self.case_action(customer, lookup, "refund", "QB-1042", True).status_code, 403)
        self.assertEqual(self.case_action(rep, lookup, "refund", "QB-1042").status_code, 422)
        self.assertEqual(self.case_action(rep, lookup, "refund", "QB-2048", True).status_code, 409)
        request = self.case_action(rep, lookup, "refund", "QB-1042", True)
        self.assertEqual(request.status_code, 200)
        refund = request.json()
        self.assertEqual(refund["amount_inr"], 349)
        self.assertEqual(self.case_action(rep, lookup, "refund", "QB-1042", True).json(), refund)
        self.assertEqual(self.post(customer, "रिफंड कब मिलेगा?").status_code, 200)
        state = self.view(rep)
        self.assertEqual(state["lookup"]["intent"], "REFUND_STATUS")
        self.assertIn(refund["id"], state["lookup"]["reply_draft"])
        self.assertIn("pending", state["lookup"]["suggestion"])
        self.assertEqual(state["lookup"]["available_actions"], [])
        self.assertEqual(state["case_actions"], [refund])
        self.assertNotIn("case_actions", self.view(customer))

    def test_standard_customer_can_escalate_but_not_initiate_direct_refund(self):
        rep, customer = self.pair("QB-C102")
        self.assertEqual(self.post(rep, "I will initiate a refund.").status_code, 200)
        lookup = self.view(rep)["lookup"]
        self.assertEqual([action["kind"] for action in lookup["available_actions"]], ["escalate"])
        self.assertIn("Escalate for supervisor review", lookup["suggestion"])
        self.assertIn("₹400", lookup["suggestion"])
        self.assertIn("send your refund request to a supervisor", lookup["reply_draft"])
        self.assertEqual(self.case_action(rep, lookup, "refund", "QB-2048", True).status_code, 409)
        self.assertEqual(self.post(rep, "I will escalate the matter to my supervisor.").status_code, 200)
        newer = self.view(rep)["lookup"]
        self.assertEqual(newer["intent"], "REVIEW_ESCALATION")
        self.assertEqual(self.case_action(rep, lookup, "escalate", "QB-2048").status_code, 409)
        record = self.case_action(rep, newer, "escalate", "QB-2048").json()
        self.assertEqual(record["status"], "open")
        self.assertEqual(self.post(customer, "When will I receive my refund?").status_code, 200)
        followup = self.view(rep)["lookup"]
        self.assertIn(record["id"], followup["reply_draft"])
        self.assertIn("Refund approval is pending", followup["suggestion"])
        self.assertEqual(followup["available_actions"], [])

    def test_food_contamination_requires_escalation_and_a_retraction_removes_the_action(self):
        rep, customer = self.pair("QB-C102")
        self.assertEqual(self.post(customer, "मेरे खाने में कॉकरोच मिले।").status_code, 200)
        lookup = self.view(rep)["lookup"]
        self.assertEqual(lookup["intent"], "FOOD_SAFETY")
        self.assertIn("Escalate now", lookup["suggestion"])
        self.assertIn("right away", lookup["reply_draft"])
        self.assertIn("food-safety", {item["data"]["id"] for item in lookup["evidence"]})
        self.assertEqual([action["kind"] for action in lookup["available_actions"]], ["escalate"])
        self.assertEqual(self.post(customer, "मैं मजाक कर रहा था, खाना अच्छा था। एस्केलेट करना नहीं है।").status_code, 200)
        state = self.view(rep)
        self.assertEqual(state["lookup"]["intent"], "WITHDRAW_ESCALATION")
        self.assertIn("What did you like", state["lookup"]["reply_draft"])
        self.assertFalse(state["lookup"].get("available_actions"))
        self.assertEqual(self.case_action(rep, lookup, "escalate", "QB-2048").status_code, 409)

    def test_food_safety_survives_refusal_and_refund_until_the_customer_retracts(self):
        rep, customer = self.pair("QB-C101")
        self.assertEqual(self.post(customer, "I found a cockroach in order QB-0936.").status_code, 200)
        for speaker, message in (
            (customer, "The complaint is real, but I don't want to escalate."),
            (customer, "I was joking about the refund, but the complaint is real."),
            (rep, "I will initiate a refund."),
            (customer, "Can I get a refund?"),
            (customer, "Did you find order QB-1042?"),
        ):
            self.assertEqual(self.post(speaker, message).status_code, 200)
            lookup = self.view(rep)["lookup"]
            self.assertEqual(lookup["intent"], "FOOD_SAFETY")
            self.assertEqual([(a["kind"], a["order_id"]) for a in lookup["available_actions"]],
                             [("escalate", "QB-0936")])
            self.assertIn("Escalate now", lookup["suggestion"])
            self.assertIn("right away", lookup["reply_draft"])
        self.assertEqual(self.case_action(rep, lookup, "refund", "QB-0936", True).status_code, 409)
        for _ in range(13):
            self.assertEqual(self.post(customer, "Okay.").status_code, 200)
        self.assertEqual(self.view(rep)["lookup"]["intent"], "FOOD_SAFETY")
        self.assertEqual(self.post(customer, "I take my complaint back.").status_code, 200)
        lookup = self.view(rep)["lookup"]
        self.assertEqual(lookup["intent"], "WITHDRAW_ESCALATION")
        self.assertFalse(lookup.get("available_actions"))
        self.assertIn("Thanks for clarifying", lookup["reply_draft"])
        self.assertEqual(self.post(customer, "Can I get a refund?").status_code, 200)
        self.assertEqual(self.view(rep)["lookup"]["intent"], "CHECK_REFUND")

    def test_denied_contamination_requires_an_actual_report_to_escalate(self):
        rep, customer = self.pair("QB-C101")
        self.assertEqual(self.post(customer, "There were no cockroaches in my food. It was fine.").status_code, 200)
        lookup = self.view(rep)["lookup"]
        self.assertEqual(lookup["status"], "no_match")
        self.assertFalse(lookup.get("available_actions"))
        self.assertEqual(self.post(customer, "There were no cockroaches, but I found glass in my meal.").status_code, 200)
        self.assertEqual(self.view(rep)["lookup"]["intent"], "FOOD_SAFETY")
        self.assertEqual(self.post(customer, "There were definitely no cockroaches.").status_code, 200)
        self.assertEqual(self.view(rep)["lookup"]["intent"], "FOOD_SAFETY")

    def test_unknown_order_food_safety_requires_confirmation_before_recording(self):
        rep, customer = self.pair("QB-C102")
        self.assertEqual(self.post(customer, "There is glass in order QB-9999.").status_code, 200)
        lookup = self.view(rep)["lookup"]
        self.assertIn("Escalate this food-safety complaint", lookup["suggestion"])
        self.assertIn("confirm the order number", lookup["reply_draft"])
        self.assertFalse(lookup.get("available_actions"))

    def test_retraction_preserves_an_existing_escalation_without_offering_another(self):
        rep, customer = self.pair("QB-C102")
        self.assertEqual(self.post(customer, "There are cockroaches in my food.").status_code, 200)
        lookup = self.view(rep)["lookup"]
        response = self.case_action(rep, lookup, "escalate", "QB-2048")
        self.assertEqual(response.status_code, 200)
        opened = self.view(rep)["lookup"]
        self.assertIn(response.json()["id"], opened["reply_draft"])
        self.assertIn("already open", opened["suggestion"])
        self.assertEqual(opened["available_actions"], [])
        self.assertEqual(self.post(customer, "Main mazaak kar raha tha, don't escalate the matter.").status_code, 200)
        state = self.view(rep)
        self.assertEqual(state["case_actions"], [response.json()])
        self.assertIn("keep the existing case", state["lookup"]["suggestion"])
        self.assertFalse(state["lookup"].get("available_actions"))

    def test_order_number_question_returns_the_current_customers_number(self):
        rep, customer = self.pair("QB-C102")
        for question in ("मेरा ऑर्डर नंबर क्या है?", "Mera order number kya hai?"):
            with self.subTest(question=question):
                self.assertEqual(self.post(customer, question).status_code, 200)
                lookup = self.view(rep)["lookup"]
                self.assertEqual(lookup["intent"], "ORDER_NUMBER")
                self.assertEqual(lookup["reply_draft"], "Your order number is QB-2048.")
                self.assertFalse(lookup.get("available_actions"))

    def test_telugu_call_and_own_order_scope(self):
        rep, customer = self.pair("QB-C102")
        self.assertEqual(customer["language"], "te-IN")
        self.assertEqual(self.post(customer, "నా ఆర్డర్ ఇంకా రాలేదు.").status_code, 200)
        lookup = self.view(rep)["lookup"]
        self.assertIn("QB-2048", {item["data"]["id"] for item in lookup["evidence"]})
        self.assertEqual(self.post(customer, "What happened to order QB-1042?").status_code, 200)
        lookup = self.view(rep)["lookup"]
        self.assertNotIn("order", {item["kind"] for item in lookup["evidence"]})
        self.assertEqual(lookup["suggestion"], "Confirm the order number with the customer.")

    def test_unknown_order_unrelated_turn_and_duplicate_id(self):
        rep, customer = self.pair("QB-C101")
        self.assertEqual(self.post(customer, "Where is order QB-9999?").status_code, 200)
        self.assertNotIn("order", {item["kind"] for item in self.view(rep)["lookup"]["evidence"]})
        turn_id = str(uuid4())
        self.assertEqual(self.post(customer, "How far away is Mars?", identifier=turn_id).status_code, 200)
        self.assertEqual(self.post(customer, "How far away is Mars?", identifier=turn_id).status_code, 200)
        state = self.view(rep)
        self.assertEqual(len(state["turns"]), 2)
        self.assertEqual(state["lookup"]["status"], "no_match")

    def test_provider_error_is_recoverable(self):
        rep, customer = self.pair("QB-C101")
        with patch("server.app.demo_lookup", side_effect=TimeoutError()):
            self.assertEqual(self.post(customer, "The order never arrived.").status_code, 200)
        self.assertEqual(self.view(rep)["lookup"]["status"], "error")
        self.assertEqual(self.post(customer, "Can I have a refund?").status_code, 200)
        self.assertEqual(self.view(rep)["lookup"]["status"], "ready")

    def test_join_code_alone_does_not_grant_role_access(self):
        rep, _ = self.pair("QB-C101")
        self.assertEqual(self.client.get(f"/api/calls/{rep['code']}").status_code, 401)
        self.assertEqual(self.client.post("/api/join", json={"code": rep["code"]}).status_code, 409)

    def test_demo_turn_translation_populates_other_languages(self):
        rep, customer = self.pair("QB-C101")
        self.assertEqual(self.post(customer, "ನನ್ನ ಆರ್ಡರ್ ಬಂದಿಲ್ಲ.").status_code, 200)
        turn = self.view(rep)["turns"][0]
        self.assertEqual(turn["text"], "ನನ್ನ ಆರ್ಡರ್ ಬಂದಿಲ್ಲ.")
        self.assertEqual(turn["translations"]["en-IN"], "My order hasn't arrived.")
        self.assertEqual(turn["translations"]["hi-IN"], "मेरा ऑर्डर अभी तक नहीं आया है।")

    def test_cloud_translation_runs_for_turns_and_tolerates_errors(self):
        rep, customer = self.pair("QB-C102")
        with patch("server.app.CLOUD", True), patch(
            "server.app.gemini_lookup", side_effect=demo_lookup,
        ), patch(
            "server.app.gemini_translate", return_value={"hi-IN": "मैं जांच करूंगा।", "kn-IN": "ನಾನು ಪರಿಶೀಲಿಸುತ್ತೇನೆ.", "te-IN": "నేను తనిఖీ చేస్తాను."},
        ):
            self.assertEqual(self.post(rep, "I will check.").status_code, 200)
        rep_turn = self.view(customer)["turns"][0]
        self.assertEqual(rep_turn["translations"]["hi-IN"], "मैं जांच करूंगा।")
        with patch("server.app.CLOUD", True), patch(
            "server.app.gemini_lookup", side_effect=demo_lookup,
        ), patch("server.app.gemini_translate", side_effect=TimeoutError()):
            self.assertEqual(self.post(customer, "My order didn't arrive.").status_code, 200)
        self.assertEqual(len(self.view(rep)["turns"]), 2)


class EvidenceResult(unittest.TestCase):
    def test_unmatched_order_shows_next_step_even_without_a_model_selection(self):
        lookup = result([], missing_order=True, selected="NONE")
        self.assertEqual(lookup["status"], "ready")
        self.assertEqual(lookup["suggestion"], "Confirm the order number with the customer.")

    def test_customer_and_order_are_shown_before_policies(self):
        cards = [{"kind": kind, "data": {"id": kind}} for kind in ("policy", "order", "customer")]
        lookup = result(cards)
        self.assertEqual([card["kind"] for card in lookup["evidence"]], ["customer", "order", "policy"])


class ConcurrentLookups(unittest.IsolatedAsyncioTestCase):
    async def test_superseded_lookup_does_not_replace_current(self):
        sessions = MemorySessions()
        token = "customer-token"
        session = new_session("QB-C101", "kn-IN", "rep-token")
        from server.sessions import join_session
        join_session(session, token)
        await sessions.create("DEMO2222", session)
        for turn_id in ("old", "new"):
            await sessions.change("DEMO2222", lambda call: append_turn(call, token, {"id": turn_id}))
        await asyncio.gather(
            sessions.change("DEMO2222", lambda call: complete_lookup(call, "new", {"status": "ready"})),
            sessions.change("DEMO2222", lambda call: complete_lookup(call, "old", {"status": "error"})),
        )
        self.assertEqual((await sessions.get("DEMO2222"))["lookup"], {"turn_id": "new", "status": "ready"})

    async def test_save_translations_merges_without_overwriting_other_turns(self):
        sessions = MemorySessions()
        token = "customer-token"
        session = new_session("QB-C101", "kn-IN", "rep-token")
        from server.sessions import join_session
        join_session(session, token)
        await sessions.create("DEMO3333", session)
        await sessions.change("DEMO3333", lambda call: append_turn(call, token, {"id": "t1", "language": "kn-IN", "text": "hi"}))
        await sessions.change("DEMO3333", lambda call: save_translations(call, "t1", {"en-IN": "hi"}))
        await sessions.change("DEMO3333", lambda call: save_translations(call, "t1", {"hi-IN": "नमस्ते"}))
        stored = await sessions.get("DEMO3333")
        self.assertEqual(stored["turns"][0]["translations"], {"en-IN": "hi", "hi-IN": "नमस्ते"})
