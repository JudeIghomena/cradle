// Signed in user shell: rail, app bar, top bar and phone tab bar. Exact port of the frame of
// design/mockups/new.html, and on chat pages of design/mockups/chat.html (work panel and its toggles),
// with the approved account menu (account-signout.html). History and Search pages add their own page rules
// (history.html, search.html, library.html) on top of new.html's frame.
import { type ReactNode, useContext, useEffect, useRef } from "react";
// Page styles first: the account rules must come after them, as in the mockup's single style block.
import "./pages/shell.css";
import "./pages/chat.css";
import "./pages/history.css";
import "./pages/search.css";
import "./pages/library.css";
import type { Me } from "../shared/session";
import { ACCOUNT_CARD_ID, AccountMenu, initials } from "../shared/ui/AccountMenu";
import { Avatar } from "../shared/ui/Avatar";
import { Icon, PageSvg, Panda, ThemeSwitch, useBodyClass, useCollapsed } from "../shared/ui/primitives";
import type { Doc } from "./chat/types";
import { toneOf } from "./library";
import { DocumentsChip } from "./pages/NewQuestion";
import { inApp, isMac, NavContext } from "./nav";

type Work = { panel: ReactNode; collapsed: boolean; toggle: () => void };

type Props = {
  me: Me;
  title: string;
  /** home: New question (new.html). chat: a conversation (chat.html, with the work panel). history and
   * search and library: history.html, search.html and library.html (new.html's frame plus their own rules). */
  page?: "home" | "chat" | "history" | "search" | "library" | "other";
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
  useEffect(() => {
    if (page !== "history" && page !== "search" && page !== "library") return;
    const name = `page-${page}`;
    document.body.classList.add(name);
    return () => document.body.classList.remove(name);
  }, [page]);
  const { push, recent, activeId, openAdd } = useContext(NavContext);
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
              <a className="new" href="/" title="New question" onClick={(e) => inApp(e, push, "/")}>
                <Icon name="plus" />
                <span className="hide-rail">New question</span>
              </a>
              <a href="/search" title="Search" onClick={(e) => inApp(e, push, "/search")}>
                <Icon name="search" />
                <span className="hide-rail">Search</span>
                <span className="kbd hide-rail">{isMac() ? "Cmd K" : "Ctrl K"}</span>
              </a>
            </div>
            <div className="nav-section">
              <div className="nav-label">Documents</div>
              <a href="/library" title="Library" onClick={(e) => inApp(e, push, "/library")}>
                <Icon name="library" />
                <span className="hide-rail">Library</span>
              </a>
              <button type="button" title="Add documents" onClick={openAdd}>
                <Icon name="upload" />
                <span className="hide-rail">Add documents</span>
              </button>
            </div>
            <div className="nav-section">
              <div className="nav-label">Conversations</div>
              <a href="/history" title="History" onClick={(e) => inApp(e, push, "/history")}>
                <Icon name="history" />
                <span className="hide-rail">History</span>
              </a>
            </div>
          </div>

          <div className="scroll hide-rail">
            {recent.length > 0 && (
              <div className="group">
                <h2>Recent</h2>
                <ul className="recent">
                  {recent.map((c) => (
                    <li key={c.id} className={c.id === activeId ? "on" : undefined}>
                      <a href={`/c/${c.id}`} style={{ color: "inherit", textDecoration: "none" }} onClick={(e) => inApp(e, push, `/c/${c.id}`)}>
                        {c.title}
                      </a>
                    </li>
                  ))}
                </ul>
              </div>
            )}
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
            <button className="btn btn-sm" type="button" onClick={openAdd}>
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
            <Avatar url={me.avatar_url} initials={avatar} />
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
                <Avatar url={me.avatar_url} initials={avatar} style={{ width: 30, height: 30, fontSize: 11 }} />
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
        <a href="/" className={page === "home" || page === "chat" ? "on" : undefined} onClick={(e) => inApp(e, push, "/")}>
          <Icon name="message-square" size={22} />
          Ask
        </a>
        <a href="/library" className={page === "library" ? "on" : undefined} onClick={(e) => inApp(e, push, "/library")}>
          <Icon name="library" size={22} />
          Library
        </a>
        <a
          href="#"
          onClick={(event) => {
            event.preventDefault();
            openAdd();
          }}
        >
          <Icon name="upload" size={22} />
          Add
        </a>
        <a href="/history" className={page === "history" ? "on" : undefined} onClick={(e) => inApp(e, push, "/history")}>
          <Icon name="history" size={22} />
          History
        </a>
      </nav>

      <AccountMenu me={me} anchor={anchor} sheet={sheet} />
    </>
  );
}
