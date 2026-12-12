// Signed in netops shell: rail, app bar, page head and phone tab bar. Exact port of the frame of
// design/mockups/netops.html; the footer opens the approved account card (account-signout.html), which
// Jude asked for in netops too. Loaded lazily so netops.css never reaches the sign in page.
import { type ReactNode, useEffect, useRef } from "react";
// Page styles first: the account rules must come after them, as in the mockup.
import "../shared/styles/netops.css";
import type { Me } from "../shared/session";
import { ACCOUNT_CARD_ID, AccountMenu, initials, sessionEnds } from "../shared/ui/AccountMenu";
import { Icon, Panda, ThemeSwitch, useCollapsed } from "../shared/ui/primitives";

type Props = { me: Me; title: string; overview?: boolean; children?: ReactNode };

export default function Shell({ me, title, overview = false, children }: Props) {
  const [collapsed, toggle] = useCollapsed("nav-collapsed", "admin");
  const anchor = useRef<HTMLButtonElement>(null);
  const sheet = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    document.title = `${title}, Cradle netops`;
  }, [title]);
  const avatar = initials(me);

  return (
    <>
      <div className="console">
        <nav className="nav photo-rail" aria-label="Netops">
          <div className="nav-head">
            <Panda mood="idle" size={30} />
            <span className="name hide-rail">Cradle</span>
            <span className="badge hide-rail">netops</span>
            <button
              className="btn btn-ghost btn-icon btn-sm"
              type="button"
              data-toggle="nav-collapsed"
              aria-label="Collapse sidebar"
              aria-expanded={!collapsed}
              onClick={toggle}
            >
              <Icon name="panel-left" />
            </button>
          </div>
          <div className="nav-sections">
            <div className="nav-section">
              <div className="nav-label">Monitor</div>
              <a className={overview ? "on" : undefined} href="/" title="Overview">
                <Icon name="layout-dashboard" />
                <span className="hide-rail">Overview</span>
              </a>
              <a href="/questions" title="Questions">
                <Icon name="message-square" />
                <span className="hide-rail">Questions</span>
              </a>
              <a href="/quality" title="Answer quality">
                <Icon name="gauge" />
                <span className="hide-rail">Answer quality</span>
              </a>
            </div>
            <div className="nav-section">
              <div className="nav-label">Manage</div>
              <a href="/users" title="Users">
                <Icon name="users" />
                <span className="hide-rail">Users</span>
              </a>
              <a href="/library" title="Library">
                <Icon name="library" />
                <span className="hide-rail">Library</span>
              </a>
            </div>
            <div className="nav-section">
              <div className="nav-label">Audit</div>
              <a href="/activity" title="Activity log">
                <Icon name="history" />
                <span className="hide-rail">Activity log</span>
              </a>
            </div>
          </div>
          <button
            className="who me-btn"
            type="button"
            popoverTarget={ACCOUNT_CARD_ID}
            aria-haspopup="menu"
            aria-expanded="false"
            title="Account"
            ref={anchor}
          >
            <span className="avatar">{avatar}</span>
            <div className="hide-rail">
              <b>{me.email}</b>
              Session ends {sessionEnds(me)}
            </div>
            {/* No hide-rail: account-signout.html marks it hide-rail, but its ui.js swaps the <i> for an svg without that class, so the approved render shows it in the collapsed rail too. */}
            <Icon name="chevrons-up-down" size={16} />
          </button>
        </nav>

        <main className="page">
          <div className="appbar">
            <Panda mood="idle" size={28} />
            <span className="title">Cradle</span>
            <span className="pill olive" style={{ height: 24, fontSize: 11 }}>
              netops
            </span>
            <div className="end">
              <ThemeSwitch className="sky-switch sm" />
              <button className="avatar-btn" type="button" aria-label="Account" onClick={() => sheet.current?.showModal()}>
                <span className="avatar" style={{ width: 30, height: 30, fontSize: 11 }}>
                  {avatar}
                </span>
              </button>
            </div>
          </div>
          <div className="page-head">
            <div>
              <h1 className="h2 large">{title}</h1>
            </div>
            <div className="actions">
              <ThemeSwitch className="sky-switch" />
            </div>
          </div>
          {children}
        </main>
      </div>
      <nav className="tabbar material" aria-label="Netops">
        <a href="/" className={overview ? "on" : undefined}>
          <Icon name="layout-dashboard" size={22} />
          Overview
        </a>
        <a href="/users">
          <Icon name="users" size={22} />
          Users
        </a>
        <a href="/library">
          <Icon name="library" size={22} />
          Library
        </a>
        <a href="/questions">
          <Icon name="message-square" size={22} />
          Questions
        </a>
        <a href="/activity">
          <Icon name="more-horizontal" size={22} />
          More
        </a>
      </nav>

      <AccountMenu me={me} anchor={anchor} sheet={sheet} />
    </>
  );
}
