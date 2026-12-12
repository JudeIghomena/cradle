// Signed in user shell: rail, app bar, top bar and phone tab bar. Exact port of the frame of
// design/mockups/new.html, and on chat pages of design/mockups/chat.html (work panel and its toggles),
// with the approved account menu (account-signout.html). The Recent list arrives with history (PR 7).
import { type ReactNode, useEffect, useRef } from "react";
// Page styles first: the account rules must come after them, as in the mockup's single style block.
import "./pages/shell.css";
import "./pages/chat.css";
import type { Me } from "../shared/session";
import { ACCOUNT_CARD_ID, AccountMenu, initials } from "../shared/ui/AccountMenu";
import { Icon, PageSvg, Panda, ThemeSwitch, useBodyClass, useCollapsed } from "../shared/ui/primitives";
import type { Doc } from "./chat/types";
import { toneOf } from "./library";
import { DocumentsChip } from "./pages/NewQuestion";

type Work = { panel: ReactNode; collapsed: boolean; toggle: () => void };

type Props = {
  me: Me;
  title: string;
  /** home: New question (new.html). chat: a conversation (chat.html, with the work panel). */
  page?: "home" | "chat" | "other";
  docs?: readonly Doc[];
  /** Questions left today; null when unknown, then the rail footer shows the email. */
  left?: number | null;
  /** Number of documents for the top bar chip on chat pages. */
  chip?: number;
  work?: Work;
  children?: ReactNode;
};

function docNote(doc: Doc): ReactNode {
  if (doc.status === "uploaded" || doc.status === "processing") {
    return (
      <div className="progress">
        <i></i>
      </div>
    );
  }
  if (doc.status === "failed") return <small>Failed</small>;
  return doc.page_count !== null ? <small>{doc.page_count === 1 ? "1 page" : `${doc.page_count} pages`}</small> : null;
}

export function Shell({ me, title, page = "other", docs = [], left = null, chip, work, children }: Props) {
  const chat = page === "chat";
  // chat.html's styles differ from new.html's only by keeping the work panel column.
  useBodyClass(chat ? "page-chat" : "page-shell");
  const [collapsed, toggle] = useCollapsed("side-collapsed", "user");
  const anchor = useRef<HTMLButtonElement>(null);
  const sheet = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    document.title = `${title}, Cradle`;
  }, [title]);
  const avatar = initials(me);

  return (
    <>
      <div className="app">
        <aside className="side photo-rail material" aria-label="Navigation">
          <div className="side-head">
            <div className="brand">
              <Panda mood="idle" size={32} />
              <span className="hide-rail">Cradle</span>
            </div>
            <button
              className="btn btn-ghost btn-icon btn-sm"
              type="button"
              data-toggle="side-collapsed"
              aria-label="Collapse sidebar"
              aria-expanded={!collapsed}
              onClick={toggle}
            >
              <Icon name="panel-left" />
            </button>
          </div>

          <div className="nav">
            <div className="nav-section">
              <a className="new" href="/" title="New question">
                <Icon name="plus" />
                <span className="hide-rail">New question</span>
              </a>
              <a href="/search" title="Search">
                <Icon name="search" />
                <span className="hide-rail">Search</span>
                <span className="kbd hide-rail">Cmd K</span>
              </a>
            </div>
            <div className="nav-section">
              <div className="nav-label">Documents</div>
              <a href="/library" title="Library">
                <Icon name="library" />
                <span className="hide-rail">Library</span>
              </a>
              <button type="button" title="Add documents">
                <Icon name="upload" />
                <span className="hide-rail">Add documents</span>
              </button>
            </div>
            <div className="nav-section">
              <div className="nav-label">Conversations</div>
              <a href="/history" title="History">
                <Icon name="history" />
                <span className="hide-rail">History</span>
              </a>
            </div>
          </div>

          <div className="scroll hide-rail">
            {docs.length > 0 && (
              <div className="group">
                <h2>Documents</h2>
                <ul className="docs">
                  {docs.map((doc) => (
                    <li key={doc.id}>
                      <span className="thumb">
                        <PageSvg tone={toneOf(doc.id, docs)} />
                      </span>
                      <span className="doc-text">
                        <div>{doc.title}</div>
                        {docNote(doc)}
                      </span>
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </div>

          <div className="promo hide-rail">
            <b>Bring your own labels</b>
            <small>Add a PDF and every answer cites its page.</small>
            <button className="btn btn-sm" type="button">
              <Icon name="upload" size={14} />
              Add documents
            </button>
          </div>
          <button
            className="me me-btn"
            type="button"
            popoverTarget={ACCOUNT_CARD_ID}
            aria-haspopup="menu"
            aria-expanded="false"
            title="Account"
            ref={anchor}
          >
            <span className="avatar">{avatar}</span>
            <div className="hide-rail">
              <b>{me.name || me.email}</b>
              <small>{left !== null ? `${left} questions left today` : me.email}</small>
            </div>
            {/* Hidden in the collapsed rail: approved by Jude 2026-12-12. */}
            <Icon name="chevrons-up-down" size={16} className="hide-rail" />
          </button>
        </aside>

        <main className="main">
          <div className="appbar">
            <Panda mood="idle" size={28} />
            <span className="title">{title}</span>
            <div className="end">
              <ThemeSwitch className="sky-switch sm" />
              {work && (
                <button
                  className="btn btn-ghost btn-icon btn-sm"
                  type="button"
                  data-toggle="work-collapsed"
                  aria-label="How Cradle answered"
                  aria-expanded={!work.collapsed}
                  onClick={work.toggle}
                >
                  <Icon name="panel-right" />
                </button>
              )}
              <button className="avatar-btn" type="button" aria-label="Account" onClick={() => sheet.current?.showModal()}>
                <span className="avatar" style={{ width: 30, height: 30, fontSize: 11 }}>
                  {avatar}
                </span>
              </button>
            </div>
          </div>
          <div className="topbar">
            <span className="title">{title}</span>
            <span className="spacer"></span>
            {chat && chip !== undefined && <DocumentsChip count={chip} />}
            <ThemeSwitch className="sky-switch" />
            {work && (
              <button
                className="btn btn-ghost btn-icon btn-sm"
                type="button"
                data-toggle="work-collapsed"
                aria-label="Show or hide how Cradle answered"
                aria-expanded={!work.collapsed}
                onClick={work.toggle}
              >
                <Icon name="panel-right" />
              </button>
            )}
          </div>
          {chat ? children : <div className="pagebody">{children}</div>}
        </main>

        {work?.panel}
      </div>

      <nav className="tabbar material" aria-label="Cradle">
        <a href="/" className={page !== "other" ? "on" : undefined}>
          <Icon name="message-square" size={22} />
          Ask
        </a>
        <a href="/library">
          <Icon name="library" size={22} />
          Library
        </a>
        <a href="#" onClick={(event) => event.preventDefault()}>
          <Icon name="upload" size={22} />
          Add
        </a>
        <a href="/history">
          <Icon name="history" size={22} />
          History
        </a>
      </nav>

      <AccountMenu me={me} anchor={anchor} sheet={sheet} />
    </>
  );
}
