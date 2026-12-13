// Netops users: exact port of design/mockups/netops-users-admins.html (approved 2026-12-13): the user table
// with search, filters and pages, the person sheet, and the Admins section with its dialogs. Names, emails
// and reasons are user supplied and render as React text only.
import { useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { navigate } from "../../shared/navigate";
import type { Me } from "../../shared/session";
import { Avatar } from "../../shared/ui/Avatar";
import { Icon, PageSvg, useBodyClass } from "../../shared/ui/primitives";
import {
  type Admins,
  type AdminRow,
  type CheckMode,
  type CheckSetting,
  type PersonDetail,
  type UserFilter,
  type UserList,
  type UserRow,
  loadAdmins,
  loadCheckSetting,
  loadPerson,
  loadUsers,
  removeAdmin,
  setCheckForEveryone,
  setCheckForPerson,
  startAddAdmin,
} from "../api";
import { ago, count, firstName, fmt, handle, initialsOf, money, percent, shortDate } from "../format";
import { inApp, NavContext } from "../nav";
import Shell from "../Shell";
import { useLoad } from "../useLoad";
import { FormError, LoadError, Modal, Pager, StatusPill, toneAt } from "../ui";
import { LimitDialog, limitField, SuspendDialog, type Target, UnsuspendDialog } from "./PersonDialogs";

export const PAGE_SIZE = 20;
const DEBOUNCE_MS = 250;
/** The fixed reason sent with a removal: the approved Remove dialog has no reason field. */
export const REMOVE_REASON = "Removed in netops by an owner.";

const FILTERS: { id: UserFilter; label: string }[] = [
  { id: "all", label: "All" },
  { id: "active", label: "Active" },
  { id: "at_limit", label: "At daily limit" },
  { id: "suspended", label: "Suspended" },
];

function Usage({ used, limit }: { used: number; limit: number | null }) {
  const width = limit ? Math.min(100, Math.round((used / limit) * 100)) : 0;
  return (
    <div className="usage">
      <div className="progress">
        <i style={{ width: `${width}%` }}></i>
      </div>
      {limit === null ? fmt(used) : `${fmt(used)} of ${fmt(limit)}`}
    </div>
  );
}

type SheetProps = {
  row: UserRow;
  /** Closed sheets stay in the page, slid away (body.drawer-collapsed), and out of reach. */
  open: boolean;
  detail: PersonDetail | null;
  defaultLimit: number | null;
  /** External check for everyone, or null until it has loaded. */
  everyone: boolean | null;
  onClose: () => void;
  onChanged: () => void;
};

const MODES: { id: CheckMode; label: (everyone: boolean) => string }[] = [
  { id: "default", label: (everyone) => `Same as everyone (${everyone ? "on" : "off"})` },
  { id: "on", label: () => "On" },
  { id: "off", label: () => "Off" },
];

/** The External check setting in the person sheet (design/mockups/netops-external-check.html). */
function CheckSettingRow({ row, detail, everyone, onChanged }: { row: UserRow; detail: PersonDetail; everyone: boolean; onChanged: () => void }) {
  const ext = detail.externalCheck!;
  const [mode, setMode] = useState<CheckMode>(ext.mode);
  const [seen, setSeen] = useState(ext.mode);
  if (seen !== ext.mode) {
    setSeen(ext.mode);
    setMode(ext.mode);
  }
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const choose = async (next: CheckMode) => {
    if (busy || next === mode) return;
    setBusy(true);
    setError(null);
    const done = await setCheckForPerson(row.id, next);
    setBusy(false);
    if (!done.ok) {
      setError(done.error);
      return;
    }
    setMode(next);
    onChanged();
  };
  const first = firstName(row.name, row.email);
  return (
    <div className="setting">
      <label id="ext-p">External check</label>
      <div className="seg" role="radiogroup" aria-labelledby="ext-p">
        {MODES.map((m) => (
          <button
            key={m.id}
            className={mode === m.id ? "chip on" : "chip"}
            type="button"
            role="radio"
            aria-checked={mode === m.id}
            disabled={busy}
            onClick={() => void choose(m.id)}
          >
            {m.label(everyone)}
          </button>
        ))}
      </div>
      <p>
        {ext.limit !== null
          ? `${first} has used ${fmt(ext.usedToday)} of ${fmt(ext.limit)} external checks today. Each check is recorded in Activity.`
          : `${first} has used ${fmt(ext.usedToday)} external checks today. Each check is recorded in Activity.`}
      </p>
      <FormError text={error} />
    </div>
  );
}

/** The person sheet (aside.drawer). */
function Sheet({ row, open, detail, defaultLimit, everyone, onClose, onChanged }: SheetProps) {
  const push = useContext(NavContext);
  const limitDialog = useRef<HTMLDialogElement>(null);
  const suspendDialog = useRef<HTMLDialogElement>(null);
  const liftDialog = useRef<HTMLDialogElement>(null);
  // The person's own limit, from the detail (never today's effective limit): empty while on the default.
  const custom = detail ? limitField(detail) : "";
  const [field, setField] = useState(custom);
  const [asked, setAsked] = useState(custom);
  const [seen, setSeen] = useState(custom);
  if (seen !== custom) {
    setSeen(custom);
    setField(custom);
    setAsked(custom);
  }
  const target: Target = { id: row.id, name: row.name, email: row.email };
  const fallbackDefault = detail?.defaultLimit ?? defaultLimit;
  const week = detail?.week ?? null;
  const path = `/users/${encodeURIComponent(row.id)}`;

  return (
    <>
      <aside className="card drawer" aria-labelledby="dname" inert={!open}>
        <div className="top">
          <Avatar url={row.avatarUrl} initials={initialsOf(row.name, row.email)} />
          <div>
            <h2 className="h3" id="dname">
              {row.name || row.email}
            </h2>
            <span className="small">{row.email}</span>
          </div>
          <button className="btn btn-ghost btn-icon btn-sm" type="button" aria-label="Close" onClick={onClose}>
            <Icon name="x" />
          </button>
        </div>
        <StatusPill status={row.status} long />
        <div className="facts">
          <div className="inset">
            <b>{fmt(week ? week.questions : row.questions7d)}</b>
            <span>Questions, 7 days</span>
          </div>
          <div className="inset">
            <b>{week ? (week.citedShare !== null ? percent(week.citedShare) : "None") : ""}</b>
            <span>Answered with sources</span>
          </div>
          <div className="inset">
            <b>{week ? fmt(week.documents) : ""}</b>
            <span>Documents uploaded</span>
          </div>
          <div className="inset">
            <b>{week?.spendUsd != null ? money(week.spendUsd) : ""}</b>
            <span>Model spend, 7 days</span>
          </div>
        </div>
        {detail && detail.documents.length > 0 && (
          <div>
            <p className="label" style={{ fontSize: 13, fontWeight: 600, color: "var(--muted)", margin: "0 0 8px" }}>
              Their documents
            </p>
            <div className="recent-docs">
              {detail.documents.slice(0, 6).map((d, i) => (
                <span key={d.id || i} className="thumb" title={d.title}>
                  <PageSvg hl={i === 0 ? 2 : undefined} tone={toneAt(i + 2)} />
                </span>
              ))}
            </div>
          </div>
        )}
        <div className="setting">
          <label htmlFor="cap">Daily question limit</label>
          <div className="row">
            <input
              className="field"
              id="cap"
              type="number"
              min={0}
              max={10000}
              value={field}
              placeholder={fallbackDefault !== null ? String(fallbackDefault) : undefined}
              onChange={(e) => setField(e.target.value)}
            />
            <button
              className="btn btn-secondary btn-sm"
              type="button"
              onClick={() => {
                setAsked(field);
                limitDialog.current?.showModal();
              }}
            >
              Save limit
            </button>
          </div>
          <p>
            {fallbackDefault !== null ? `Overrides the default of ${fallbackDefault} for this person only.` : "Overrides the default for this person only."}
          </p>
        </div>
        {detail?.externalCheck && everyone !== null && <CheckSettingRow row={row} detail={detail} everyone={everyone} onChanged={onChanged} />}
        <div className="actions-row">
          <a className="btn btn-secondary btn-sm" href={path} onClick={(e) => inApp(e, push, path)}>
            <Icon name="history" size={15} />
            View activity
          </a>
          {row.status === "suspended" ? (
            <button className="btn btn-secondary btn-sm" type="button" onClick={() => liftDialog.current?.showModal()}>
              <Icon name="check" size={15} />
              Unsuspend
            </button>
          ) : (
            <button className="btn btn-danger btn-sm" type="button" onClick={() => suspendDialog.current?.showModal()}>
              <Icon name="ban" size={15} />
              Suspend
            </button>
          )}
        </div>
      </aside>
      <LimitDialog dialog={limitDialog} target={target} defaultLimit={fallbackDefault} initial={asked} onDone={onChanged} />
      <SuspendDialog dialog={suspendDialog} target={target} onDone={onChanged} />
      <UnsuspendDialog dialog={liftDialog} target={target} onDone={onChanged} />
    </>
  );
}

/** Reads ?admin_added= and ?admin_error= once, then removes them from the address bar. */
function useAdminResult(): { added: string | null; error: boolean } {
  const [result] = useState(() => {
    const params = new URLSearchParams(window.location.search);
    return { added: params.get("admin_added"), error: params.has("admin_error") };
  });
  useEffect(() => {
    const url = new URL(window.location.href);
    if (url.searchParams.has("admin_added") || url.searchParams.has("admin_error")) {
      url.searchParams.delete("admin_added");
      url.searchParams.delete("admin_error");
      window.history.replaceState(null, "", url.pathname + url.search + url.hash);
    }
  }, []);
  return result;
}

const readCheckSetting = (_: unknown, signal: AbortSignal) => loadCheckSetting(signal);

/** The External check strip above the table (section.ext-setting): Off or On for everyone. */
function CheckStrip({ setting, limit, onChanged }: { setting: CheckSetting; limit: number | null; onChanged: (enabled: boolean) => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const choose = async (enabled: boolean) => {
    if (busy || enabled === setting.enabled) return;
    setBusy(true);
    setError(null);
    const done = await setCheckForEveryone(enabled);
    setBusy(false);
    if (done.ok) onChanged(enabled);
    else setError(done.error);
  };
  return (
    <section className="card panel ext-setting" aria-labelledby="ext-t">
      <span className="icon-badge" aria-hidden="true">
        <Icon name="globe" size={20} />
      </span>
      <div>
        <h2 className="h3" id="ext-t">
          External check
        </h2>
        <p className="small">
          Lets people compare a cited answer with web sources, one click at a time. Web text is shown apart and never enters the answer.
          {limit !== null ? ` ${fmt(limit)} checks a person a day.` : ""}
        </p>
        <FormError text={error} />
      </div>
      <div className="seg" role="radiogroup" aria-label="External check for everyone">
        {[false, true].map((on) => (
          <button
            key={String(on)}
            className={setting.enabled === on ? "chip on" : "chip"}
            type="button"
            role="radio"
            aria-checked={setting.enabled === on}
            disabled={busy}
            onClick={() => void choose(on)}
          >
            {on ? "On for everyone" : "Off"}
          </button>
        ))}
      </div>
    </section>
  );
}

const adminFirst = (a: AdminRow) => firstName(a.name, a.email);

const readAdmins = (_: unknown, signal: AbortSignal) => loadAdmins(signal);
const readUsers = (q: Query, signal: AbortSignal) => loadUsers({ filter: q.filter, q: q.q, limit: PAGE_SIZE, offset: q.offset }, signal);
const readPerson = (k: { id: string | null }, signal: AbortSignal) => (k.id ? loadPerson(k.id, signal) : Promise.resolve(null));

function AdminsPanel() {
  const result = useAdminResult();
  const [attempt, setAttempt] = useState(0);
  const adminsKey = useMemo(() => ({ attempt }), [attempt]);
  const { data: admins, failed } = useLoad<{ attempt: number }, Admins>(adminsKey, readAdmins);
  const [email, setEmail] = useState("");
  const [addError, setAddError] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const [removing, setRemoving] = useState<AdminRow | null>(null);
  const [removeError, setRemoveError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState(false);
  const addDialog = useRef<HTMLDialogElement>(null);
  const addedDialog = useRef<HTMLDialogElement>(null);
  const removeDialog = useRef<HTMLDialogElement>(null);
  const shownAdded = useRef(false);


  // The return from Google: shown only when the address really is on the admin list, since anyone can
  // type the link.
  const added = result.added?.toLowerCase() ?? null;
  const confirmed = !!added && !!admins?.items.some((a) => a.email.toLowerCase() === added);
  useEffect(() => {
    if (confirmed && !shownAdded.current) {
      shownAdded.current = true;
      addedDialog.current?.showModal();
    }
  }, [confirmed]);

  const start = async () => {
    if (adding) return;
    setAdding(true);
    setAddError(null);
    const started = await startAddAdmin(email.trim());
    setAdding(false);
    if (started.ok) navigate(started.url);
    else setAddError(started.error);
  };

  const remove = async () => {
    if (!removing || busy) return;
    setBusy(true);
    setRemoveError(null);
    const done = await removeAdmin(removing.email, REMOVE_REASON);
    setBusy(false);
    if (!done.ok) {
      setRemoveError(done.error);
      return;
    }
    removeDialog.current?.close();
    setAttempt((n) => n + 1);
  };

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(`${window.location.origin}/`);
      setCopied(true);
    } catch {
      setCopied(false);
    }
  };

  const owner = admins?.isOwner === true;
  const name = removing ? adminFirst(removing) : "";

  return (
    <section className="card panel admins" style={{ marginTop: 12 }}>
      <div className="panel-head">
        <div>
          <h2 className="h3">Admins</h2>
          <p className="small">People who can sign in to netops. Owners are set in Railway and cannot be removed here.</p>
        </div>
        {owner && (
          <button
            className="btn btn-primary btn-sm"
            type="button"
            onClick={() => {
              setAddError(null);
              addDialog.current?.showModal();
            }}
          >
            <Icon name="user-plus" size={14} />
            Add admin
          </button>
        )}
      </div>
      {result.error && (
        <p role="alert" style={{ margin: "0 0 12px", fontSize: 13.5, color: "var(--risk)" }}>
          The admin was not added. Start again with Add admin.
        </p>
      )}
      {failed && <LoadError what="Admins" onRetry={() => setAttempt((n) => n + 1)} />}
      {!failed && admins && (
        <>
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr>
                  <th style={{ width: "100%" }}>Admin</th>
                  <th>Role</th>
                  <th>Added by</th>
                  <th className="right">Last seen</th>
                  <th>
                    <span className="sr-only">Actions</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {admins.items.map((a) => (
                  <tr key={a.email}>
                    <td>
                      <div className="user">
                        <Avatar url={a.avatarUrl} initials={initialsOf(a.name, a.email)} />
                        <div>
                          <b>{a.name || handle(a.email)}</b>
                          <span>{a.email}</span>
                        </div>
                      </div>
                    </td>
                    <td>
                      {a.owner ? (
                        <span className="pill olive" style={{ height: 24, fontSize: 12 }}>
                          Owner
                        </span>
                      ) : (
                        <span className="pill" style={{ height: 24, fontSize: 12 }}>
                          Admin
                        </span>
                      )}
                    </td>
                    <td className="small hide-m">{a.owner ? "Railway" : [handle(a.addedBy), shortDate(a.addedAt)].filter(Boolean).join(", ")}</td>
                    <td className="right small hide-m">{a.lastSeenAt ? ago(a.lastSeenAt) : "Never"}</td>
                    {owner && a.removable ? (
                      <td className="right act">
                        <button
                          className="btn btn-ghost btn-sm"
                          type="button"
                          aria-label={`Remove ${a.email}`}
                          onClick={() => {
                            setRemoving(a);
                            setRemoveError(null);
                            removeDialog.current?.showModal();
                          }}
                        >
                          Remove
                        </button>
                      </td>
                    ) : (
                      <td className="act"></td>
                    )}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="pager">
            <span className="info">{admins.max !== null ? `${fmt(admins.count)} of ${fmt(admins.max)} admins.` : `${count(admins.count, "admin")}.`}</span>
          </div>
        </>
      )}

      <Modal
        id="add-admin"
        dialog={addDialog}
        icon="user-plus"
        title="Add an admin"
        lead="They sign in to netops with this Google account. It must not already be a Cradle user account."
        foot={
          <>
            <button className="btn btn-secondary" type="button" onClick={() => addDialog.current?.close()}>
              Cancel
            </button>
            <button className="btn btn-primary" type="button" disabled={!email.includes("@") || adding} onClick={() => void start()}>
              Continue to Google
            </button>
          </>
        }
      >
        <div className="reason" style={{ marginTop: 0 }}>
          <label htmlFor="admin-email">Google account email</label>
          <input
            className="field"
            id="admin-email"
            type="email"
            placeholder="name@cradlenest.app"
            maxLength={320}
            value={email}
            onChange={(e) => setEmail(e.target.value)}
          />
        </div>
        <ul className="consequences" style={{ marginTop: 16 }}>
          <li>
            <Icon name="lock" size={16} />
            To confirm, you will sign in with Google again.
          </li>
        </ul>
        <FormError text={addError} />
      </Modal>

      <Modal
        id="admin-added"
        dialog={addedDialog}
        icon="check"
        title="Admin added"
        lead={`${added ?? ""} can now sign in to netops. Tell them to use this address at ${window.location.host}.`}
        foot={
          <>
            <button className="btn btn-secondary" type="button" onClick={() => void copy()}>
              <Icon name="copy" size={16} />
              {copied ? "Sign-in link copied" : "Copy sign-in link"}
            </button>
            <button className="btn btn-primary" type="button" onClick={() => addedDialog.current?.close()}>
              Done
            </button>
          </>
        }
      />

      <Modal
        id="remove-admin"
        dialog={removeDialog}
        icon="shield-ban"
        risk
        title={`Remove ${name} as an admin?`}
        lead={removing?.email ?? ""}
        foot={
          <>
            <button className="btn btn-secondary" type="button" onClick={() => removeDialog.current?.close()}>
              Cancel
            </button>
            <button className="btn btn-danger" type="button" disabled={busy} onClick={() => void remove()}>
              Remove {name}
            </button>
          </>
        }
      >
        <ul className="consequences">
          <li>
            <Icon name="log-out" size={16} />
            {name} is signed out of netops on every device right away.
          </li>
          <li>
            <Icon name="lock" size={16} />
            Their account can no longer sign in to netops.
          </li>
          <li>
            <Icon name="history" size={16} />
            This is saved in the activity log.
          </li>
        </ul>
        <FormError text={removeError} />
      </Modal>
    </section>
  );
}

type Query = { filter: UserFilter; q: string; offset: number; attempt: number };

export function Users({ me }: { me: Me }) {
  useBodyClass("page-netops-users");
  const [text, setText] = useState("");
  const [query, setQuery] = useState<Query>({ filter: "all", q: "", offset: 0, attempt: 0 });
  const { data: list, failed } = useLoad<Query, UserList>(query, readUsers);
  const [selected, setSelected] = useState<string | null>(null);
  const [detailAttempt, setDetailAttempt] = useState(0);
  const detailKey = useMemo(() => ({ id: selected, attempt: detailAttempt }), [selected, detailAttempt]);
  const { data: detail } = useLoad<{ id: string | null }, PersonDetail | null>(detailKey, readPerson);

  const [settingAttempt, setSettingAttempt] = useState(0);
  const settingKey = useMemo(() => ({ attempt: settingAttempt }), [settingAttempt]);
  const { data: loadedSetting } = useLoad<{ attempt: number }, CheckSetting>(settingKey, readCheckSetting);
  // The switch as last saved here, until the next read of the setting replaces it.
  const [saved, setSaved] = useState<{ from: CheckSetting; enabled: boolean } | null>(null);
  const setting = loadedSetting && saved?.from === loadedSetting ? { ...loadedSetting, enabled: saved.enabled } : loadedSetting;

  const row = list?.items.find((u) => u.id === selected) ?? null;
  // The last person shown stays in the sheet while it slides away.
  const [lastRow, setLastRow] = useState<UserRow | null>(null);
  if (row && row !== lastRow) setLastRow(row);
  const open = row !== null;

  // Before paint, so the sheet never shows open for a moment while nobody is selected.
  useLayoutEffect(() => {
    document.body.classList.toggle("drawer-collapsed", !open);
    return () => document.body.classList.remove("drawer-collapsed");
  }, [open]);

  useEffect(() => {
    const timer = setTimeout(() => {
      const q = text.trim();
      setQuery((cur) => (cur.q === q ? cur : { ...cur, q, offset: 0 }));
    }, DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [text]);


  const refresh = useCallback(() => {
    setQuery((cur) => ({ ...cur, attempt: cur.attempt + 1 }));
    setDetailAttempt((n) => n + 1);
  }, []);

  // The subtitle counts everyone: remembered from an unsearched load, never the search result.
  const [everyone, setEveryone] = useState<number | null>(null);
  if (list && list.q === "" && list.counts.all !== everyone) setEveryone(list.counts.all);
  const all = everyone ?? 0;

  // After a suspend or unsuspend the filtered list can shrink below the page shown: step back to its last page.
  if (list && query.offset > 0 && query.offset >= list.total) {
    const last = Math.max(0, Math.floor((list.total - 1) / PAGE_SIZE) * PAGE_SIZE);
    setQuery((cur) => (cur.offset === query.offset ? { ...cur, offset: last } : cur));
  }

  return (
    <Shell me={me} title="Users" active="users" sub={list && everyone !== null ? list.signupOpen ? `${count(all, "person", "people")}. Anyone with a Google account can sign up.` : `${count(all, "person", "people")}.` : undefined}>
      {setting && (
        <CheckStrip
          setting={setting}
          limit={setting.limit ?? detail?.externalCheck?.limit ?? null}
          onChanged={(enabled) => {
            setSaved({ from: loadedSetting!, enabled });
            setSettingAttempt((n) => n + 1);
            setDetailAttempt((n) => n + 1);
          }}
        />
      )}
      <div className="toolbar">
        <label className="search">
          <span className="sr-only">Search users</span>
          <Icon name="search" size={16} />
          <input className="field" type="search" placeholder="Search by name or email" value={text} onChange={(e) => setText(e.target.value)} />
        </label>
        {FILTERS.map((f) => (
          <button
            key={f.id}
            className={query.filter === f.id ? "chip on" : "chip"}
            type="button"
            aria-pressed={query.filter === f.id}
            onClick={() => setQuery((cur) => ({ ...cur, filter: f.id, offset: 0 }))}
          >
            {f.label} {list ? fmt(list.counts[f.id]) : ""}
          </button>
        ))}
      </div>

      <section className="card panel" style={{ padding: "6px 8px" }}>
        {failed && <LoadError what="Users" onRetry={() => setQuery((cur) => ({ ...cur, attempt: cur.attempt + 1 }))} />}
        {!failed && list && (
          <>
            <div className="table-wrap">
              <table className="table">
                <thead>
                  <tr>
                    <th style={{ width: "100%" }}>Person</th>
                    <th>Status</th>
                    <th>Today</th>
                    <th className="right">7 days</th>
                    <th className="right">Joined</th>
                    <th className="right">Last seen</th>
                  </tr>
                </thead>
                <tbody>
                  {list.items.length === 0 && (
                    <tr>
                      <td colSpan={6} className="small">
                        {query.q ? `Nobody matches "${query.q}".` : "Nobody here yet."}
                      </td>
                    </tr>
                  )}
                  {list.items.map((u) => (
                    <tr
                      key={u.id}
                      className={u.id === selected ? "row-link on" : "row-link"}
                      tabIndex={0}
                      aria-label={`Open ${u.name || u.email}`}
                      onClick={() => setSelected(u.id)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter" || e.key === " ") {
                          e.preventDefault();
                          setSelected(u.id);
                        }
                      }}
                    >
                      <td>
                        <div className="user">
                          <Avatar url={u.avatarUrl} initials={initialsOf(u.name, u.email)} />
                          <div>
                            <b>{u.name || u.email}</b>
                            <span>{u.email}</span>
                          </div>
                        </div>
                      </td>
                      <td>
                        <StatusPill status={u.status} />
                      </td>
                      <td className="hide-m">
                        <Usage used={u.usedToday} limit={u.limit} />
                      </td>
                      <td className="right num hide-m">{fmt(u.questions7d)}</td>
                      <td className="right small hide-m">{shortDate(u.joinedAt)}</td>
                      <td className="right small hide-m">{ago(u.lastSeenAt)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <Pager offset={query.offset} size={PAGE_SIZE} total={list.total} onPage={(offset) => setQuery((cur) => ({ ...cur, offset }))} />
          </>
        )}
      </section>

      <AdminsPanel />

      {lastRow && (
        <Sheet
          key={lastRow.id}
          row={lastRow}
          open={open}
          detail={detail?.id === lastRow.id ? detail : null}
          defaultLimit={null}
          everyone={setting ? setting.enabled : null}
          onClose={() => setSelected(null)}
          onChanged={refresh}
        />
      )}
    </Shell>
  );
}
