// Signed in user shell: rail, app bar, top bar and phone tab bar. Exact port of the frame of
// design/mockups/new.html, with the approved account menu (account-signout.html). The Recent and
// Documents lists and the Add documents modal arrive with their data in Phases 2 and 3.
import { type ReactNode, useEffect, useRef } from "react";
// Page styles first: the account rules must come after them, as in the mockup's single style block.
import "./pages/shell.css";
import type { Me } from "../shared/session";
import { ACCOUNT_CARD_ID, AccountMenu, initials } from "../shared/ui/AccountMenu";
import { Icon, Panda, ThemeSwitch, useBodyClass, useCollapsed } from "../shared/ui/primitives";

type Props = { me: Me; title: string; home?: boolean; children?: ReactNode };

export function Shell({ me, title, home = false, children }: Props) {
  useBodyClass("page-shell");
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

          <div className="scroll hide-rail"></div>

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
              <small>{me.email}</small>
            </div>
            {/* No hide-rail: account-signout.html marks it hide-rail, but its ui.js swaps the <i> for an svg without that class, so the approved render shows it in the collapsed rail too. */}
            <Icon name="chevrons-up-down" size={16} />
          </button>
        </aside>

        <main className="main">
          <div className="appbar">
            <Panda mood="idle" size={28} />
            <span className="title">{title}</span>
            <div className="end">
              <ThemeSwitch className="sky-switch sm" />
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
            <ThemeSwitch className="sky-switch" />
          </div>
          <div className="pagebody">{children}</div>
        </main>
      </div>

      <nav className="tabbar material" aria-label="Cradle">
        <a href="/" className={home ? "on" : undefined}>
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
