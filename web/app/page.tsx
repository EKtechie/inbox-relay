"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";

type ActionKind = "reply" | "task" | "event";
type Pending = {
  thread_id: string; index: number; kind: ActionKind; urgency?: string; subject?: string;
  title?: string; sender?: string; summary?: string; preview?: string; source_excerpt?: string;
  attachments?: string[]; attachment_signals?: string[];
  editable?: Record<string, string | null>; calendar_choices?: { key: string; label: string }[];
};
type Activity = { text: string; at: string; kind?: string; subject?: string; sender?: string; status?: string; file?: string };
type Dashboard = {
  pending: Pending[]; snoozed_count: number; activity: Activity[];
  status: { dry_run: boolean; calendar_backend: string; poll_seconds: number; last_poll?: string; last_error?: string };
};

async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, { ...init, headers: { "Content-Type": "application/json", ...init?.headers } });
  const body = await response.json();
  if (!response.ok) throw new Error(body.detail || "Request failed.");
  return body;
}

function displayTime(value?: string) {
  return value ? new Date(value).toLocaleString() : "Not yet";
}

export function Dashboard({ reviewOnly = false }: { reviewOnly?: boolean }) {
  const [data, setData] = useState<Dashboard>();
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [editing, setEditing] = useState<string | null>(null);
  const [drafts, setDrafts] = useState<Record<string, string>>({});

  const refresh = useCallback(async () => {
    try { setData(await api<Dashboard>("/api/dashboard")); }
    catch (error) { setNotice(error instanceof Error ? error.message : "Could not connect to Inbox Relay."); }
  }, []);

  useEffect(() => { refresh(); const timer = setInterval(refresh, 15000); return () => clearInterval(timer); }, [refresh]);

  async function checkInbox() {
    setBusy(true);
    try {
      const result = await api<{ fetched: number; pending_count: number }>("/api/check", { method: "POST", body: "{}" });
      setNotice(result.fetched ? `Inbox checked — ${result.pending_count} action(s) need review.` : "Inbox checked. No new mail.");
      await refresh();
    } catch (error) { setNotice(error instanceof Error ? error.message : "Inbox check failed."); }
    finally { setBusy(false); }
  }

  async function decide(item: Pending, decision: "approve" | "skip") {
    setBusy(true);
    try {
      const text = item.kind === "reply" && editing === item.thread_id ? (drafts[item.thread_id] ?? item.preview) : null;
      await api(`/api/approvals/${item.thread_id}/${item.index}`, { method: "POST", body: JSON.stringify({ decision, text, edit: null }) });
      setNotice(decision === "approve" ? "Approved. Inbox Relay is carrying out the action." : "Suggestion skipped.");
      setEditing(null); await refresh();
    } catch (error) { setNotice(error instanceof Error ? error.message : "Could not save your decision."); }
    finally { setBusy(false); }
  }

  async function snooze(item: Pending) {
    setBusy(true);
    try { await api(`/api/approvals/${item.thread_id}/${item.index}/snooze`, { method: "POST", body: JSON.stringify({ hours: 4 }) }); setNotice("Suggestion snoozed for four hours."); await refresh(); }
    catch (error) { setNotice(error instanceof Error ? error.message : "Could not snooze this suggestion."); }
    finally { setBusy(false); }
  }

  const pending = data?.pending ?? [];
  const displayedPending = reviewOnly ? pending : pending.slice(0, 3);
  return <main>
    <nav aria-label="Main navigation"><Link href="/">Overview</Link><Link className={reviewOnly ? "selected" : ""} href="/review">Needs review {pending.length ? <b>{pending.length}</b> : null}</Link></nav>
    <header><div><span className="eyebrow">Inbox operations</span><h1>{reviewOnly ? "Approval queue" : "Inbox Relay"}</h1><p>{reviewOnly ? "Review every suggested action before Inbox Relay carries it out." : "Your inbox, ready for a decision."}</p></div>
      <button className="primary" disabled={busy} onClick={checkInbox}>{busy ? "Working…" : "Check inbox"}</button></header>
    {!reviewOnly && <section className="stats"><Stat label="Needs your review" value={String(pending.length)} /><Stat label="Calendar" value={data?.status.calendar_backend ?? "Loading…"} /><Stat label="Last check" value={displayTime(data?.status.last_poll)} /></section>}
    {notice && <p className="notice" role="status">{notice}</p>}
    {data?.status.last_error && <p className="error">The last inbox check failed. Check the Python service logs.</p>}
    <section><div className="section-title"><div><h2>Approval queue</h2><p>Nothing is sent, created, or scheduled until you approve it.</p></div><span>{data?.snoozed_count ? `${data.snoozed_count} snoozed` : "Auto-refreshes"}</span></div>
      {!pending.length ? <div className="empty"><strong>You’re all caught up.</strong><p>New suggested actions will appear here.</p></div> : <div className="cards">{displayedPending.map(item => <article className="card" key={`${item.thread_id}-${item.index}`}>
        <div className="meta"><span className={`tag ${item.kind}`}>{item.kind}</span><span>{item.urgency ?? "normal"} priority</span></div>
        <h3>{item.title || item.subject || "Email action"}</h3><p className="sender">From {item.sender || "unknown sender"}</p><p>{item.summary}</p>
        {!!item.attachment_signals?.length && <p className="attachment-hints">Attachment hints: {item.attachment_signals.join(", ")}</p>}
        <label>Suggested {item.kind === "reply" ? "reply" : "action"}</label>
        {item.kind === "reply" && editing === item.thread_id ? <textarea value={drafts[item.thread_id] ?? item.preview ?? ""} onChange={event => setDrafts({ ...drafts, [item.thread_id]: event.target.value })} /> : <pre>{item.preview}</pre>}
        {item.source_excerpt && <details><summary>Read original email</summary><pre>{item.source_excerpt}</pre></details>}
        <footer>{item.kind === "reply" && <button onClick={() => setEditing(editing === item.thread_id ? null : item.thread_id)}>{editing === item.thread_id ? "Hide editor" : "Edit draft"}</button>}<span /><button disabled={busy} onClick={() => snooze(item)}>Snooze 4h</button><button disabled={busy} onClick={() => decide(item, "skip")}>Skip</button><button className="primary" disabled={busy} onClick={() => decide(item, "approve")}>{item.kind === "reply" ? "Approve reply" : "Approve"}</button></footer>
      </article>)}</div>}
      {!reviewOnly && pending.length > displayedPending.length && <p className="more"><Link href="/review">View all {pending.length} actions waiting for review →</Link></p>}
    </section>
    <section className="activity"><div className="section-title"><div><h2>Recent activity</h2><p>A record of completed work.</p></div></div>{(data?.activity ?? []).slice(0, 10).map((item, index) => <div className="activity-row" key={`${item.at}-${index}`}><div><strong>{item.text}</strong><small>{[item.kind, item.subject, item.sender].filter(Boolean).join(" · ")} · {displayTime(item.at)}</small></div>{item.file && <a href={`/api/calendar/${encodeURIComponent(item.file)}`}>Download .ics</a>}</div>)}</section>
  </main>;
}

function Stat({ label, value }: { label: string; value: string }) { return <div><span>{label}</span><strong>{value}</strong></div>; }

export default function Home() { return <Dashboard />; }
