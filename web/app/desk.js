'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import { useMicrophone } from './microphone';

const LANGUAGES = { 'kn-IN': 'Kannada', 'te-IN': 'Telugu', 'en-IN': 'English', 'hi-IN': 'Hindi' };
const DEMO_TURNS = {
  'kn-IN': ['ನನ್ನ ಆರ್ಡರ್ ಬಂದಿಲ್ಲ.', 'ನನಗೆ ಹಣ ಮರುಪಾವತಿ ಸಿಗುತ್ತದೆಯೇ?'],
  'te-IN': ['నా ఆర్డర్ ఇంకా రాలేదు.', 'నా డబ్బు తిరిగి వస్తుందా?'],
};
const money = new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR', maximumFractionDigits: 0 });
const clock = new Intl.DateTimeFormat('en-IN', { hour: 'numeric', minute: '2-digit', timeZone: 'Asia/Kolkata' });

async function request(path, { token, body } = {}) {
  const headers = token ? { Authorization: 'Bearer ' + token } : {};
  if (body) headers['Content-Type'] = 'application/json';
  const response = await fetch('/api' + path, {
    method: body ? 'POST' : 'GET', headers, body: body && JSON.stringify(body),
    cache: 'no-store', signal: AbortSignal.timeout(23000),
  });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    const problem = new Error(typeof data.detail === 'string' ? data.detail : 'The request failed. Try again.');
    problem.status = response.status;
    throw problem;
  }
  return response.json();
}

function Brand({ role }) {
  return <header className="masthead"><div className="masthead-inner">
    <div className="identity"><span className="mark" aria-hidden="true"><i /><i /><i /><i /></span> Anuvadh</div>
    <span className="workspace">{role === 'rep' ? 'QuickBite Support' : 'QuickBite Customer'}</span>
  </div></header>;
}

function Evidence({ lookup, mode, customerTurn, onUseReply, canUseReply, pending, records, onAction }) {
  const [choice, setChoice] = useState(null);
  const [delivery, setDelivery] = useState(false);
  const [payment, setPayment] = useState(false);
  const [saving, setSaving] = useState(false);
  const [actionError, setActionError] = useState('');
  const current = choice?.turnId === lookup?.turn_id && !pending ? choice : null;
  const label = { refund: 'Initiate refund', escalate: 'Escalate matter' };

  async function confirmAction(event) {
    event.preventDefault();
    setSaving(true);
    setActionError('');
    try {
      await onAction({
        kind: current.kind, order_id: current.order_id, turn_id: current.turnId,
        delivery_verified: delivery, payment_verified: payment,
      });
      setChoice(null);
    } catch (error) {
      setActionError(error.message);
    } finally {
      setSaving(false);
    }
  }
  const status = lookup?.status ?? 'idle';
  const decision = ['CHECK_REFUND', 'REFUND_STATUS', 'FOOD_SAFETY', 'REVIEW_ESCALATION', 'WITHDRAW_ESCALATION', 'ORDER_NUMBER'].includes(lookup?.intent);
  const messages = {
    idle: 'Order details and policies will appear after the customer’s first turn.',
    loading: 'Looking up relevant details…',
    no_match: 'No matching order details or policies for this turn.',
    error: 'The lookup failed. Ask the customer to repeat their question or type it again.',
  };
  return <aside className="panel evidence" aria-label="Support evidence">
    <div className="panel-title"><h2>Agent assist</h2><span className="source">{mode === 'local' ? 'Simulated lookup' : 'Gemini'}</span></div>
    <div className="evidence-body" aria-live="polite">
      {messages[status] && <p className={'empty ' + (status === 'error' ? 'error' : '')}>{messages[status]}</p>}
      {customerTurn && <section className="latest-question">
        <h3>Latest customer message</h3><p lang={customerTurn.language}>{customerTurn.text}</p>
      </section>}
      {pending && status !== 'loading' && <p className="muted">Checking the latest conversation turn…</p>}
      {lookup?.suggestion && <section className="suggestion">
        <h3>{decision ? 'Recommended action' : 'What to check'}</h3><p>{lookup.suggestion}</p>
      </section>}
      {lookup?.reply_draft && <section className="reply-draft">
        <h3>Suggested reply</h3><p>{lookup.reply_draft}</p>
        <button type="button" onClick={() => onUseReply(lookup.reply_draft)} disabled={!canUseReply}>Use in reply</button>
      </section>}
      {Boolean(lookup?.available_actions?.length) && <section className="case-actions">
        <h3>Case actions</h3>
        <div className="action-buttons">{lookup.available_actions.map(action =>
          <button type="button" key={action.kind} disabled={pending || saving} onClick={() => {
            setChoice({ ...action, turnId: lookup.turn_id });
            setDelivery(false);
            setPayment(false);
            setActionError('');
          }}>{label[action.kind]}</button>
        )}</div>
        {current && <form className="action-confirm" onSubmit={confirmAction}>
          <p><strong>{label[current.kind]}</strong> for {current.order_id}
            {current.kind === 'refund' && ' · ' + money.format(current.amount_inr)}</p>
          <p className="muted">Demo record only.</p>
          {current.kind === 'refund' && <>
            <label><input type="checkbox" checked={delivery} onChange={event => setDelivery(event.target.checked)} />I verified the delivery is missing</label>
            <label><input type="checkbox" checked={payment} onChange={event => setPayment(event.target.checked)} />I verified the payment and amount</label>
          </>}
          <div className="action-buttons">
            <button className="primary" disabled={saving || (current.kind === 'refund' && !(delivery && payment))}>
              {saving ? 'Saving…' : 'Confirm ' + (current.kind === 'refund' ? 'refund request' : 'escalation')}
            </button>
            <button type="button" disabled={saving} onClick={() => setChoice(null)}>Cancel</button>
          </div>
        </form>}
        {actionError && <p className="error" role="alert">{actionError}</p>}
      </section>}
      {Boolean(records?.length) && <section className="case-actions">
        <h3>Recorded actions</h3>
        <ul>{records.map(item => <li key={item.id}>
          <strong>{item.kind === 'refund' ? 'Refund pending review' : 'Escalation open'}</strong>
          <span className="record-id">{item.id} · {item.order_id}</span>
        </li>)}</ul>
      </section>}
      {Boolean(lookup?.evidence?.length) && <h3 className="evidence-label">Order facts and policies</h3>}
      {lookup?.evidence?.map(({ kind, data }) => <section className="evidence-row" key={kind + data.id}>
        {kind === 'order' && <>
          <h4>Order <span className="record-id">#{data.id}</span></h4>
          <p>{data.item}</p><dl><div><dt>Status</dt><dd>{data.status}</dd></div>
            <div><dt>Total</dt><dd>{money.format(data.amount_inr)}</dd></div>
            <div><dt>Status updated</dt><dd>{clock.format(new Date(data.status_at))} IST</dd></div></dl>
        </>}
        {kind === 'customer' && <>
          <h4>Customer <span className="record-id">{data.id}</span></h4>
          <p>{data.name} <span className="muted">· {data.city}</span></p>
          <p className="muted">{data.tier} member</p>
        </>}
        {kind === 'policy' && <details open>
          <summary><span>{data.title}</span><small>{data.section}</small></summary>
          <p>{data.body}</p>
        </details>}
      </section>)}
    </div>
  </aside>;
}

export default function CallDesk({ role }) {
  const rep = role === 'rep';
  const storageKey = 'anuvadh-call-' + role;
  const [config, setConfig] = useState(null);
  const [configError, setConfigError] = useState('');
  const [selected, setSelected] = useState('');
  const [supportKey, setSupportKey] = useState('');
  const [joinCode, setJoinCode] = useState('');
  const [call, setCall] = useState(null);
  const [state, setState] = useState(null);
  const activeCode = useRef(null);
  const transcript = useRef(null);
  const messageInput = useRef(null);
  const [language, setLanguage] = useState(rep ? 'en-IN' : 'kn-IN');
  const [draft, setDraft] = useState('');
  const [busy, setBusy] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState('');
  const [connection, setConnection] = useState('');
  const [copyStatus, setCopyStatus] = useState('');

  function loadConfig() {
    setConfigError('');
    request('/config').then(data => {
      setConfig(data);
      setSelected(data.customers[0]?.id ?? '');
    }).catch(() => setConfigError('The demo server could not be reached.'));
  }

  useEffect(() => {
    loadConfig();
    setJoinCode(new URLSearchParams(location.search).get('code') ?? '');
    try {
      const previous = JSON.parse(sessionStorage.getItem(storageKey));
      if (previous) {
        activeCode.current = previous.code;
        setCall(previous);
        setLanguage(previous.language);
      }
    } catch {
      sessionStorage.removeItem(storageKey);
    }
  }, [storageKey]);

  const refresh = useCallback(async () => {
    if (!call) return;
    const next = await request('/calls/' + call.code, { token: call.token });
    if (activeCode.current !== call.code) return;
    setState(current => {
      if (current && (next.case_actions?.length ?? 0) < (current.case_actions?.length ?? 0)) return current;
      if (!current || next.turns.length > current.turns.length) return next;
      if (next.turns.length < current.turns.length) return current;
      if (current.assist_pending === false && next.assist_pending &&
        current.lookup?.turn_id === next.lookup?.turn_id && current.lookup?.status === next.lookup?.status) return current;
      return next.lookup?.status === 'loading'
        && current.lookup?.turn_id === next.lookup.turn_id
        && current.lookup.status !== 'loading' ? current : next;
    });
    setConnection('');
  }, [call]);

  useEffect(() => {
    if (!call) return;
    let ended = false;
    let timer;
    async function poll() {
      try {
        await refresh();
      } catch (problem) {
        if (ended) return;
        if (problem.status === 404 || problem.status === 403) {
          sessionStorage.removeItem(storageKey);
          activeCode.current = null;
          setCall(null);
          setState(null);
          setError(problem.message);
          return;
        }
        setConnection('Connection interrupted. Reconnecting…');
      }
      if (!ended) timer = setTimeout(poll, 800);
    }
    void poll();
    return () => { ended = true; clearTimeout(timer); };
  }, [call, refresh, storageKey]);

  const mic = useMicrophone(call, language, () => { void refresh().catch(() => {}); });
  const turnCount = state?.turns.length;
  useEffect(() => {
    if (transcript.current) transcript.current.scrollTop = transcript.current.scrollHeight;
  }, [turnCount, mic.preview]);

  async function connect(event) {
    event.preventDefault();
    setBusy(true);
    setError('');
    try {
      const data = await request(rep ? '/calls' : '/join', {
        body: rep ? { customer_id: selected, support_key: supportKey } : { code: joinCode },
      });
      sessionStorage.setItem(storageKey, JSON.stringify(data));
      setLanguage(data.language);
      setState(null);
      activeCode.current = data.code;
      setCall(data);
      setSupportKey('');
      setCopyStatus('');
    } catch (problem) {
      setError(problem.message);
    } finally {
      setBusy(false);
    }
  }

  async function send(text, speaker = role, turnLanguage = language) {
    if (!text.trim() || submitting) return;
    setSubmitting(true);
    setError('');
    try {
      await request('/calls/' + call.code + '/turns', {
        token: call.token, body: { id: crypto.randomUUID(), text, speaker, language: turnLanguage },
      });
      setDraft(current => current === text ? '' : current);
      await refresh();
    } catch (problem) {
      setError(problem.message);
    } finally {
      setSubmitting(false);
    }
  }

  async function submitCaseAction(body) {
    await request('/calls/' + call.code + '/actions', { token: call.token, body });
    await refresh();
  }

  async function copyLink() {
    const url = new URL('/customer/', location.href);
    url.searchParams.set('code', call.code);
    try {
      await navigator.clipboard.writeText(url.href);
      setCopyStatus('Link copied');
    } catch {
      setCopyStatus('Open /customer/ on the other device and enter the call code.');
    }
  }

  function leave() {
    sessionStorage.removeItem(storageKey);
    activeCode.current = null;
    setCall(null);
    setState(null);
    setDraft('');
    setError('');
    setConnection('');
  }

  const mode = config?.mode;
  const demoLanguage = state?.customer_language ?? call?.customer?.language;
  const demoTurns = DEMO_TURNS[demoLanguage] ?? DEMO_TURNS['kn-IN'];
  const micBusy = mic.stage !== 'idle';
  const recording = mic.stage === 'recording';
  const customerTurn = state?.turns.findLast(turn => turn.speaker === 'customer');

  function useReply(text) {
    setDraft(text);
    messageInput.current?.focus();
  }

  return <>
    <Brand role={role} />
    <main className={rep ? 'main' : 'main customer-main'}>
      <div className="page-heading"><div><h1>{rep ? 'Support desk' : 'Customer call'}</h1>
        <p>{rep ? 'Read the conversation, check Agent assist, then reply to the customer.' : 'Join your QuickBite support representative.'}</p></div>
        {mode && <span className="mode"><span className="dot" />{mode === 'cloud' ? 'Google Cloud' : 'Local demo'}</span>}
      </div>
      {configError && <div className="notice" role="alert">{configError} <button onClick={loadConfig}>Retry</button></div>}
      {!call ? <form className="panel setup" onSubmit={connect}>
        <h2>{rep ? 'Start a demo call' : 'Enter your call code'}</h2>
        {rep ? <>
          <label>Demo customer<select value={selected} onChange={e => setSelected(e.target.value)} required>
            {!config && <option value="">Loading customers…</option>}
            {config?.customers.map(customer => <option key={customer.id} value={customer.id}>
              {customer.name} · {customer.city} · {LANGUAGES[customer.language]}
            </option>)}
          </select></label>
          {mode === 'cloud' && <label>Support access key<input type="password" autoComplete="off" value={supportKey}
            onChange={e => setSupportKey(e.target.value)} required /></label>}
        </> : <label>Call code<input className="code-input" placeholder="ABCDEFG2" maxLength={8} autoComplete="off"
          autoCapitalize="characters" value={joinCode} onChange={e => setJoinCode(e.target.value.toUpperCase())} required /></label>}
        <button className="primary" disabled={busy || !config || (rep ? !selected : joinCode.length !== 8)}>
          {busy ? 'Connecting…' : rep ? 'Start call' : 'Join call'}</button>
        {error && <p className="error" role="alert">{error}</p>}
      </form> : <>
        <section className="panel call-bar" aria-label="Call details">
          <div><strong>{rep ? call.customer.name : 'Connected to QuickBite'}</strong>
            <p>{rep ? (state?.customer_joined ? 'Customer connected' : 'Waiting for customer to join') : mode === 'cloud' ? 'Your microphone is off until you start speaking.' : 'Type a turn to add it to the call.'}</p></div>
          <div className="call-actions">
            {rep && <><div className="join-code"><span>Call code</span><strong>{call.code}</strong></div>
              <button type="button" onClick={copyLink}>Copy join link</button></>}
            <button type="button" onClick={leave} disabled={micBusy || submitting}>Leave call</button>
          </div>
        </section>
        {copyStatus && <p className="notice" role="status">{copyStatus}</p>}
        {connection && <p className="notice" role="status">{connection}</p>}
        <div className={rep ? 'desk-grid' : ''}>
          <section className="panel transcript">
            <div className="panel-title"><h2>Conversation</h2></div>
            <div className="turns" ref={transcript} role="log" aria-label="Transcript turns" aria-live="polite">
              {!state?.turns.length && !mic.preview && <p className="empty">Conversation turns will appear here.</p>}
              {state?.turns.map(turn => {
                const translated = turn.language !== language ? turn.translations?.[language] : null;
                const displayLanguage = translated ? language : turn.language;
                return <article className={'turn ' + turn.speaker} key={turn.id}>
                  <div><strong>{turn.speaker === role ? 'You' : turn.speaker === 'rep' ? 'QuickBite Support' : 'Customer'}</strong>
                    <small>{LANGUAGES[displayLanguage]}</small></div><p lang={displayLanguage}>{translated || turn.text}</p>
                </article>;
              })}
              {mic.preview && <p className="interim" lang={language}>{mic.preview}</p>}
            </div>
            <div className="compose">
              <div><h3>{rep ? 'Reply to the customer' : 'Message support'}</h3>
                {rep && <p className="muted compose-help">Your replies appear in the conversation on the customer’s phone.</p>}</div>
              <div className="voice-row">
                <label>{mode === 'cloud' ? 'Speaking language' : 'Turn language'}<select value={language} disabled={micBusy} onChange={e => setLanguage(e.target.value)}>
                  {Object.entries(LANGUAGES).map(([tag, name]) => <option key={tag} value={tag}>{name}</option>)}
                </select></label>
                {mode === 'cloud' && <button type="button" className={recording ? 'recording' : 'primary'}
                  disabled={micBusy && !recording} onClick={recording ? () => mic.stop() : mic.start}>
                  {recording ? 'Finish speaking' : mic.stage === 'connecting' ? 'Connecting mic…'
                    : mic.stage === 'finishing' ? 'Saving turn…' : 'Start speaking'}
                </button>}
              </div>
              <form className="turn-form" onSubmit={e => { e.preventDefault(); void send(draft); }}>
                <label className="sr-only" htmlFor="turn">{rep ? 'Type your reply' : 'Type your message'}</label>
                <input ref={messageInput} id="turn" placeholder={rep ? 'Type your reply…' : 'Type your message…'}
                  value={draft} onChange={e => setDraft(e.target.value)} maxLength={1200} />
                <button type="submit" className="primary" disabled={!draft.trim() || submitting || micBusy}>
                  {submitting ? 'Sending…' : rep ? 'Send reply' : 'Send message'}</button>
              </form>
              {mode === 'local' && rep && <div className="demo-actions">
                <button disabled={submitting} onClick={() => send(demoTurns[0], 'customer', demoLanguage)}>Play missing-order turn</button>
                <button disabled={submitting} onClick={() => send(demoTurns[1], 'customer', demoLanguage)}>Play refund follow-up</button>
              </div>}
              {recording && <p className="muted compose-help" role="status">Listening through pauses. Tap Finish speaking when done.</p>}
              {mic.notice && <p className="muted compose-help" role="status">{mic.notice}</p>}
              {(error || mic.error) && <p className="error" role="alert">{error || mic.error}</p>}
              {mic.recovered && <section className="reply-draft">
                <h3>Captured before the interruption</h3><p>{mic.recovered}</p>
                <button type="button" disabled={!!draft.trim()} onClick={() => {
                  useReply(mic.recovered);
                  mic.dismissRecovery();
                }}>Use captured text</button>
              </section>}
            </div>
          </section>
          {rep && <Evidence lookup={state?.lookup} mode={mode} customerTurn={customerTurn}
            onUseReply={useReply} canUseReply={!draft.trim() && !submitting && !micBusy && !state?.assist_pending}
            pending={submitting || state?.assist_pending} records={state?.case_actions} onAction={submitCaseAction} />}
        </div>
      </>}
    </main>
  </>;
}
