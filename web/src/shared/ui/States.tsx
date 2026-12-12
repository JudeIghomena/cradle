// Full page error states. Exact ports of design/mockups/state-not-found.html, state-error.html and their
// netops versions (approved 2026-12-12); the cards themselves are the approved design-system cards.
import { useEffect } from "react";
import { Icon, Panda, useBodyClass } from "./primitives";
import "../styles/states.css";

/** Inside the signed in shell, in place of the page body. */
export function NotFound({ text, action, home = "/" }: { text: string; action: string; home?: string }) {
  return (
    <div className="state-page">
      <div className="card state">
        <Panda mood="unsure" size={54} />
        <span className="tag">Page not found</span>
        <div className="h3">This page is not here</div>
        <p>{text}</p>
        <div className="row">
          <button className="btn btn-secondary btn-sm" type="button" onClick={() => window.location.assign(home)}>
            {action}
          </button>
        </div>
      </div>
    </div>
  );
}

/** Shown when the session check itself fails, before anyone is known to be signed in, so no shell. */
export function ServerError({ title }: { title: string }) {
  useBodyClass("page-error");
  useEffect(() => {
    document.title = title;
  }, [title]);
  return (
    <main className="state-page">
      <div className="card state">
        <span className="ico ink">
          <Icon name="refresh-cw" size={22} />
        </span>
        <span className="tag">Server error</span>
        <div className="h3">Cradle could not load</div>
        <p>Something failed on our side. Try again in a moment.</p>
        <div className="row">
          <button className="btn btn-secondary btn-sm" type="button" onClick={() => window.location.reload()}>
            Try again
          </button>
        </div>
      </div>
    </main>
  );
}
