// The signed in netops app: routes and in app navigation. A lazy chunk of its own (with the Shell and the
// page styles), so netops.css never reaches the sign in page.
//   /             Overview (netops.html)
//   /users        Users and admins (netops-users-admins.html)
//   /users/{id}   Person page (netops-person.html)
//   /library      Library (netops-library.html)
//   /questions    Questions (netops-questions.html)
//   /quality      Answer quality (netops-quality.html, without the feedback blocks: PR 13 contract)
//   /activity     Activity log (netops-activity.html)
// Every other path shows the approved page not found state.
import type { Me } from "../shared/session";
import { NotFound } from "../shared/ui/States";
import { NavContext, usePath } from "./nav";
import { Activity } from "./pages/Activity";
import { Library } from "./pages/Library";
import { Overview } from "./pages/Overview";
import { Person } from "./pages/Person";
import { Quality } from "./pages/Quality";
import { Questions } from "./pages/Questions";
import { Users } from "./pages/Users";
import Shell from "./Shell";

const PERSON = /^\/users\/([^/]+)\/?$/;

function Route({ me, path }: { me: Me; path: string }) {
  const pathname = path.split("?")[0]!;
  if (pathname === "/") return <Overview me={me} />;
  if (pathname === "/users" || pathname === "/users/") return <Users me={me} />;
  if (pathname === "/library" || pathname === "/library/") return <Library me={me} />;
  if (pathname === "/questions" || pathname === "/questions/") return <Questions me={me} />;
  if (pathname === "/quality" || pathname === "/quality/") return <Quality me={me} />;
  if (pathname === "/activity" || pathname === "/activity/") return <Activity me={me} />;
  const person = PERSON.exec(pathname);
  if (person) {
    let id: string;
    try {
      id = decodeURIComponent(person[1]!);
    } catch {
      id = "";
    }
    if (id) return <Person key={id} me={me} id={id} />;
  }
  return (
    <Shell me={me} title="Page not found">
      <NotFound text="The link may be old. Go back to the overview." action="Back to overview" />
    </Shell>
  );
}

export default function Console({ me }: { me: Me }) {
  const [path, push] = usePath();
  return (
    <NavContext.Provider value={push}>
      <Route me={me} path={path} />
    </NavContext.Provider>
  );
}
