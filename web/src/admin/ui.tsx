// Pieces the netops pages share: the pager, the segmented period switch, dialogs, status and outcome
// pills and the load error card. Each renders the mockups' markup so the approved CSS applies unchanged.
import { type ReactNode, type RefObject, useEffect, useLayoutEffect, useRef, useState } from "react";
import "../shared/styles/states.css";
import { Icon } from "../shared/ui/primitives";
import type { Outcome, Status } from "./api";
import { fmt } from "./format";

/** Page numbers to show: first, last, the current page and its neighbours, "..." for the gaps. */
export function pageList(current: number, last: number): (number | "gap")[] {
  if (last <= 1) return [1];
  const set = new Set([1, last, current - 1, current, current + 1]);
  if (current <= 2) [2, 3].forEach((p) => set.add(p));
  if (current >= last - 1) [last - 1, last - 2].forEach((p) => set.add(p));
  const pages = [...set].filter((p) => p >= 1 && p <= last).sort((a, b) => a - b);
  const out: (number | "gap")[] = [];
  pages.forEach((p, i) => {
    if (i > 0 && p - pages[i - 1]! > 1) out.push("gap");
    out.push(p);
  });
  return out;
}

type PagerProps = { offset: number; size: number; total: number; onPage: (offset: number) => void };

/** "Showing 1 to 5 of 2,406" and the page buttons (netops.html, netops-users.html). */
export function Pager({ offset, size, total, onPage }: PagerProps) {
  const last = Math.max(1, Math.ceil(total / size));
  const current = Math.floor(offset / size) + 1;
  const go = (page: number) => onPage((page - 1) * size);
  return (
    <div className="pager">
      <span className="info">
        {total === 0 ? "Showing 0 of 0" : `Showing ${fmt(offset + 1)} to ${fmt(Math.min(offset + size, total))} of ${fmt(total)}`}
      </span>
      <button type="button" disabled={current <= 1} aria-label="Previous page" onClick={() => go(current - 1)}>
        <Icon name="chevron-left" size={16} />
      </button>
      {pageList(current, last).map((p, i) =>
        p === "gap" ? (
          <span key={`gap${i}`} className="gap">
            ...
          </span>
        ) : (
          <button key={p} type="button" aria-current={p === current ? "page" : undefined} onClick={() => go(p)}>
            {fmt(p)}
          </button>
        ),
      )}
      <button type="button" disabled={current >= last} aria-label="Next page" onClick={() => go(current + 1)}>
        <Icon name="chevron-right" size={16} />
      </button>
    </div>
  );
}

type SegmentedProps<T> = { label: string; options: { value: T; text: string }[]; value: T; onChange: (value: T) => void };

/** The segmented control; the thumb slides under the pressed button, as ui.js places it. */
export function Segmented<T extends string | number>({ label, options, value, onChange }: SegmentedProps<T>) {
  const root = useRef<HTMLDivElement>(null);
  const thumb = useRef<HTMLSpanElement>(null);
  const index = Math.max(0, options.findIndex((o) => o.value === value));
  useLayoutEffect(() => {
    const place = () => {
      const pressed = root.current?.querySelectorAll<HTMLButtonElement>("button")[index];
      if (!pressed || !thumb.current) return;
      thumb.current.style.width = `${pressed.offsetWidth}px`;
      thumb.current.style.transform = `translateX(${pressed.offsetLeft - 3}px)`;
    };
    place();
    window.addEventListener("resize", place);
    return () => window.removeEventListener("resize", place);
  }, [index]);
  return (
    <div className="segmented" role="group" aria-label={label} ref={root}>
      <span className="thumb" ref={thumb}></span>
      {options.map((o) => (
        <button key={o.value} type="button" aria-pressed={o.value === value} onClick={() => onChange(o.value)}>
          {o.text}
        </button>
      ))}
    </div>
  );
}

type ModalProps = {
  id: string;
  dialog: RefObject<HTMLDialogElement | null>;
  icon: string;
  risk?: boolean;
  title: ReactNode;
  lead?: ReactNode;
  children?: ReactNode;
  foot: ReactNode;
  onClose?: () => void;
};

/** A dialog in the mockups' modal markup; a click on the backdrop closes it. */
export function Modal({ id, dialog, icon, risk = false, title, lead, children, foot, onClose }: ModalProps) {
  return (
    <dialog
      className="modal"
      id={id}
      aria-labelledby={`${id}-t`}
      ref={dialog}
      onClick={(e) => e.target === e.currentTarget && e.currentTarget.close()}
      onClose={onClose}
    >
      <div className="modal-head">
        <span className={risk ? "icon-badge risk" : "icon-badge"}>
          <Icon name={icon} size={20} />
        </span>
        <div>
          <h2 className="h3" id={`${id}-t`}>
            {title}
          </h2>
          {lead !== undefined && <p>{lead}</p>}
        </div>
        <button className="btn btn-ghost btn-icon btn-sm" type="button" aria-label="Close" onClick={() => dialog.current?.close()}>
          <Icon name="x" />
        </button>
      </div>
      {children !== undefined && <div className="modal-body">{children}</div>}
      <div className="modal-foot">{foot}</div>
    </dialog>
  );
}

/** A write's error inside a dialog. Plain text, in the risk colour. */
export function FormError({ text }: { text: string | null }) {
  if (!text) return null;
  return (
    <p role="alert" style={{ margin: "12px 0 0", fontSize: 13.5, color: "var(--risk)" }}>
      {text}
    </p>
  );
}

export function StatusPill({ status, long = false }: { status: Status; long?: boolean }) {
  if (status === "suspended") return <span className="status off">Suspended</span>;
  if (status === "at_limit")
    return (
      <span className="status warn" style={long ? { alignSelf: "flex-start" } : undefined}>
        {long ? "At daily limit, resets at midnight UTC" : "At daily limit"}
      </span>
    );
  return <span className="status ok">Active</span>;
}

/** The result pill of a question. short: "Cited, 2" on the person page; else "Cited, 3 sources". */
export function OutcomePill({ outcome, sources, label, short = false }: { outcome: Outcome; sources: number; label: string | null; short?: boolean }) {
  if (outcome === "answered")
    return <span className="status ok">{short ? `Cited, ${sources}` : `Cited, ${sources} ${sources === 1 ? "source" : "sources"}`}</span>;
  if (outcome === "refused") return <span className="status off">Not in documents</span>;
  if (outcome === "safety") return <span className="status risk">Safety response</span>;
  // Flagged without a safety response; counted with safety responses in the outcome charts.
  if (outcome === "declined") return <span className="status risk">Declined</span>;
  if (outcome === "failed") return <span className="status risk">Failed</span>;
  return <span className="status warn">{label || "Other"}</span>;
}

/** A panel or page that could not load, with a way to try again (design-system state card). */
export function LoadError({ what, onRetry }: { what: string; onRetry: () => void }) {
  return (
    <div className="state-page">
      <div className="card state">
        <span className="ico ink">
          <Icon name="refresh-cw" size={22} />
        </span>
        <span className="tag">Server error</span>
        <div className="h3">{what} could not load</div>
        <p>Something failed on our side. Try again in a moment.</p>
        <div className="row">
          <button className="btn btn-secondary btn-sm" type="button" onClick={onRetry}>
            Try again
          </button>
        </div>
      </div>
    </div>
  );
}

/** Cover colours for page drawings, in the mockups' order (default olive first). */
export const TONES = ["var(--olive-700)", "#3E5A6B", "#7A4E2D", "#5B4A78", "#8A8F7E"];
export const toneAt = (i: number) => TONES[i % TONES.length];

export type MenuItem = { label: string; icon: string; onSelect: () => void; risk?: boolean };

/**
 * A row's "More actions" button and its small menu. No mockup draws this menu, so it reuses the approved
 * account card (.account, .account-item; account.css loads with the Shell). Opened from state, placed under the button, closed by Escape, a
 * click outside or a choice. Clicks never reach the row behind it.
 */
export function RowMenu({ label, items }: { label: string; items: MenuItem[] }) {
  const [open, setOpen] = useState(false);
  const [at, setAt] = useState<{ top: number; right: number }>({ top: 0, right: 0 });
  const button = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      const t = e.target as Node;
      if (!menu.current?.contains(t) && !button.current?.contains(t)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setOpen(false);
        button.current?.focus();
      }
    };
    const onScroll = () => setOpen(false);
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    window.addEventListener("resize", onScroll);
    menu.current?.querySelector<HTMLButtonElement>("button")?.focus();
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
      window.removeEventListener("resize", onScroll);
    };
  }, [open]);
  const toggle = () => {
    const r = button.current?.getBoundingClientRect();
    if (r) setAt({ top: r.bottom + 6, right: Math.max(8, window.innerWidth - r.right) });
    setOpen((o) => !o);
  };
  return (
    <>
      <button
        className="btn btn-ghost btn-icon btn-sm"
        type="button"
        aria-label={label}
        aria-haspopup="menu"
        aria-expanded={open}
        ref={button}
        onClick={(e) => {
          e.stopPropagation();
          toggle();
        }}
      >
        <Icon name="more-horizontal" size={16} />
      </button>
      {open && (
        <div
          className="account"
          role="menu"
          aria-label={label}
          ref={menu}
          style={{ position: "fixed", top: at.top, right: at.right, width: 200, zIndex: 20 }}
          onClick={(e) => e.stopPropagation()}
        >
          {items.map((item) => (
            <button
              key={item.label}
              className="account-item"
              type="button"
              role="menuitem"
              style={item.risk ? { color: "var(--risk)" } : undefined}
              onClick={() => {
                setOpen(false);
                item.onSelect();
              }}
            >
              <Icon name={item.icon} size={16} />
              {item.label}
            </button>
          ))}
        </div>
      )}
    </>
  );
}
