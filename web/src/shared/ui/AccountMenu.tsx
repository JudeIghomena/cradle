// Account card for both apps. Exact port of design/mockups/account-signout.html (approved 2026-12-12):
// a popover above the rail footer on wider screens, the same content as a bottom sheet on phones.
import { type RefObject, useEffect, useRef } from "react";
import { navigate } from "../navigate";
import type { Me } from "../session";
import { Avatar } from "./Avatar";
import { Icon } from "./primitives";
import "../styles/account.css";

export const ACCOUNT_CARD_ID = "account";

/** Two letters for the avatar: first and last word of the name, else the email. */
export function initials(me: Pick<Me, "name" | "email">): string {
  const words = me.name.trim().split(/\s+/).filter(Boolean);
  const letters = words.length > 1 ? words[0]![0]! + words[words.length - 1]![0]! : (words[0] ?? me.email).slice(0, 2);
  return letters.toUpperCase();
}

/** "15:42", the local time the session ends. */
export function sessionEnds(me: Pick<Me, "session_expires_at">): string {
  return new Date(me.session_expires_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
}

/**
 * Asks the server to end every session of the account, then goes to / (the sign in page) even if that
 * request fails. Resolves to whether the server confirmed it; never rejects.
 */
export async function signOut(): Promise<boolean> {
  let ok = false;
  try {
    ok = (await fetch("/api/auth/signout", { method: "POST", credentials: "same-origin" })).ok;
  } catch {
    ok = false;
  }
  navigate("/");
  return ok;
}

function Who({ me }: { me: Me }) {
  return (
    <div className="account-head">
      <Avatar url={me.avatar_url} initials={initials(me)} />
      <div>
        <b>{me.name || me.email}</b>
        <small>{me.email}</small>
      </div>
    </div>
  );
}

function Session({ me }: { me: Me }) {
  return (
    <div className="account-meta">
      <Icon name="shield-check" size={15} />
      Signed in with Google until {sessionEnds(me)}
    </div>
  );
}

type Props = {
  me: Me;
  /** The rail footer button (popoverTarget="account") the card opens above. */
  anchor: RefObject<HTMLButtonElement | null>;
  /** The phone sheet, opened by the app bar avatar. */
  sheet: RefObject<HTMLDialogElement | null>;
};

export function AccountMenu({ me, anchor, sheet }: Props) {
  const card = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const el = card.current;
    if (!el) return;
    const onToggle = (event: Event) => {
      const open = (event as ToggleEvent).newState === "open";
      anchor.current?.setAttribute("aria-expanded", String(open));
      const at = anchor.current?.getBoundingClientRect();
      if (!open || !at) return;
      // Just above the rail footer, aligned with its left edge.
      el.style.position = "fixed";
      el.style.left = `${at.left}px`;
      el.style.top = `${at.top - el.offsetHeight - 8}px`;
      el.querySelector<HTMLButtonElement>("[role=menuitem]")?.focus();
    };
    el.addEventListener("toggle", onToggle);
    return () => el.removeEventListener("toggle", onToggle);
  }, [anchor]);

  return (
    <>
      <div className="account" id={ACCOUNT_CARD_ID} popover="" role="menu" aria-label="Account" ref={card}>
        <Who me={me} />
        <Session me={me} />
        <button className="account-item" type="button" role="menuitem" onClick={() => void signOut()}>
          <Icon name="log-out" size={17} />
          Sign out
        </button>
      </div>

      <dialog
        className="modal account-sheet"
        id="account-sheet"
        aria-label="Account"
        ref={sheet}
        onClick={(event) => event.target === event.currentTarget && event.currentTarget.close()}
      >
        <div className="modal-body">
          <Who me={me} />
          <Session me={me} />
          <button className="btn btn-secondary" type="button" onClick={() => void signOut()}>
            <Icon name="log-out" size={16} />
            Sign out
          </button>
        </div>
      </dialog>
    </>
  );
}
