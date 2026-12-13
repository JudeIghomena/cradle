// The account dialogs shared by the person sheet (netops-users-admins.html) and the person page
// (netops-person.html): change limit, suspend, and lifting a suspension. Each write carries the reason the
// admin types, which the API saves in the activity log.
import { type RefObject, useState } from "react";
import { Icon } from "../../shared/ui/primitives";
import { type Done, setLimit, suspendUser, unsuspendUser } from "../api";
import { firstName } from "../format";
import { FormError, Modal } from "../ui";

export type Target = { id: string; name: string; email: string };

const LIMIT_MAX = 10000;
const REASON_MAX = 300;

/** "Sam" and "Sam's". */
function names(t: Target) {
  const first = firstName(t.name, t.email);
  return { first, owner: first.endsWith("s") ? `${first}'` : `${first}'s`, full: t.name || t.email };
}

/** The limit typed in the field: a whole number from 0 to 10000, empty for the default, else undefined. */
export function parseLimit(text: string): number | null | undefined {
  const t = text.trim();
  if (t === "") return null;
  if (!/^\d+$/.test(t)) return undefined;
  const n = Number(t);
  return n <= LIMIT_MAX ? n : undefined;
}

function Reason({ id, value, onChange, placeholder }: { id: string; value: string; onChange: (v: string) => void; placeholder: string }) {
  return (
    <div className="reason">
      <label htmlFor={id}>Reason, saved in the activity log</label>
      <textarea id={id} placeholder={placeholder} maxLength={REASON_MAX} value={value} onChange={(e) => onChange(e.target.value)} />
    </div>
  );
}

/** Runs a write, keeps the dialog open with the API's message on failure, closes it on success. */
function useWrite(dialog: RefObject<HTMLDialogElement | null>, onDone: () => void) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const run = async (write: () => Promise<Done>, saved?: () => void) => {
    if (busy) return;
    setBusy(true);
    setError(null);
    const result = await write();
    setBusy(false);
    if (!result.ok) {
      setError(result.error);
      return;
    }
    saved?.();
    dialog.current?.close();
    onDone();
  };
  return { busy, error, run, reset: () => setError(null) };
}

/** The limit field starts empty for someone on the default, so saving it keeps them on the default. */
export function limitField(p: { limit: number | null; limitIsDefault: boolean }): string {
  return p.limitIsDefault || p.limit === null ? "" : String(p.limit);
}

type LimitProps = {
  dialog: RefObject<HTMLDialogElement | null>;
  target: Target;
  defaultLimit: number | null;
  /** The value the field starts with each time the dialog opens. */
  initial: string;
  onDone: () => void;
};

/** Change limit, as netops-person.html's #limit. */
export function LimitDialog({ dialog, target, defaultLimit, initial, onDone }: LimitProps) {
  const n = names(target);
  const [value, setValue] = useState(initial);
  const [reason, setReason] = useState("");
  const [seen, setSeen] = useState(initial);
  const write = useWrite(dialog, onDone);
  // A new starting value (the sheet's field, another person) refills the dialog.
  if (seen !== initial) {
    setSeen(initial);
    setValue(initial);
    setReason("");
  }
  const limit = parseLimit(value);
  const ready = limit !== undefined && reason.trim() !== "";
  return (
    <Modal
      id="limit"
      dialog={dialog}
      icon="gauge"
      title={`Change ${n.owner} daily limit`}
      lead={defaultLimit !== null ? `Overrides the default of ${defaultLimit} for ${n.first} only.` : `Overrides the default for ${n.first} only.`}
      onClose={write.reset}
      foot={
        <>
          <button className="btn btn-ghost" type="button" onClick={() => dialog.current?.close()}>
            Cancel
          </button>
          <button
            className="btn btn-primary"
            type="button"
            disabled={!ready || write.busy}
            onClick={() => void write.run(() => setLimit(target.id, limit ?? null, reason.trim()), () => setReason(""))}
          >
            Save limit
          </button>
        </>
      }
    >
      <label style={{ display: "block", fontWeight: 600, fontSize: 14, marginBottom: 6 }} htmlFor="lim">
        Questions a day
      </label>
      <input
        className="field"
        id="lim"
        placeholder={defaultLimit !== null ? String(defaultLimit) : undefined}
        type="number"
        min={0}
        max={LIMIT_MAX}
        style={{ width: 140 }}
        value={value}
        onChange={(e) => setValue(e.target.value)}
      />
      <Reason id="lim-r" value={reason} onChange={setReason} placeholder="For example: formulary review this week" />
      <FormError text={limit === undefined ? `Enter a whole number from 0 to ${LIMIT_MAX.toLocaleString("en-US")}.` : write.error} />
    </Modal>
  );
}

type ActionProps = { dialog: RefObject<HTMLDialogElement | null>; target: Target; onDone: () => void };

/** Suspend, as the mockups' #suspend. */
export function SuspendDialog({ dialog, target, onDone }: ActionProps) {
  const n = names(target);
  const [reason, setReason] = useState("");
  const write = useWrite(dialog, () => {
    setReason("");
    onDone();
  });
  return (
    <Modal
      id="suspend"
      dialog={dialog}
      icon="ban"
      risk
      title={`Suspend ${n.full}?`}
      lead="You can lift a suspension at any time."
      onClose={write.reset}
      foot={
        <>
          <button className="btn btn-secondary" type="button" onClick={() => dialog.current?.close()}>
            Cancel
          </button>
          <button
            className="btn btn-danger"
            type="button"
            disabled={reason.trim() === "" || write.busy}
            onClick={() => void write.run(() => suspendUser(target.id, reason.trim()))}
          >
            Suspend {n.first}
          </button>
        </>
      }
    >
      <ul className="consequences">
        <li>
          <Icon name="log-out" size={16} />
          {n.first} is signed out on every device right away.
        </li>
        <li>
          <Icon name="lock" size={16} />
          New sign-ins with {target.email} are refused.
        </li>
        <li>
          <Icon name="file-text" size={16} />
          Their documents and history are kept.
        </li>
      </ul>
      <Reason id="why" value={reason} onChange={setReason} placeholder="For example: repeated automated questions" />
      <FormError text={write.error} />
    </Modal>
  );
}

/** Lifting a suspension: no mockup of its own, so it follows #suspend's layout. */
export function UnsuspendDialog({ dialog, target, onDone }: ActionProps) {
  const n = names(target);
  const [reason, setReason] = useState("");
  const write = useWrite(dialog, () => {
    setReason("");
    onDone();
  });
  return (
    <Modal
      id="unsuspend"
      dialog={dialog}
      icon="check"
      title={`Lift the suspension on ${n.full}?`}
      lead="They can sign in again right away."
      onClose={write.reset}
      foot={
        <>
          <button className="btn btn-secondary" type="button" onClick={() => dialog.current?.close()}>
            Cancel
          </button>
          <button
            className="btn btn-primary"
            type="button"
            disabled={reason.trim() === "" || write.busy}
            onClick={() => void write.run(() => unsuspendUser(target.id, reason.trim()))}
          >
            Unsuspend {n.first}
          </button>
        </>
      }
    >
      <ul className="consequences">
        <li>
          <Icon name="shield-check" size={16} />
          Sign-ins with {target.email} are accepted again.
        </li>
        <li>
          <Icon name="file-text" size={16} />
          Their documents and history are as they were.
        </li>
      </ul>
      <Reason id="why-lift" value={reason} onChange={setReason} placeholder="For example: confirmed with the person" />
      <FormError text={write.error} />
    </Modal>
  );
}
