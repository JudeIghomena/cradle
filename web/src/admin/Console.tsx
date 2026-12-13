// The signed in netops app: routes and in app navigation. A lazy chunk of its own (with the Shell and the
// page styles), so netops.css never reaches the sign in page.
//   /             Overview (netops.html)
//   /users        Users and admins (netops-users-admins.html)
//   /users/{id}   Person page (netops-person.html)
// Every other path, including the pages not built yet (/questions, /quality, /library, /activity), shows
// the approved page not found state.
import type { Me } from "../shared/session";
import { NotFound } from "../shared/ui/States";
import { NavContext, usePath } from "./nav";
import { Overview } from "./pages/Overview";
import { Person } from "./pages/Person";
import { Users } from "./pages/Users";
import Shell from "./Shell";

const PERSON = /^\/users\/([^/]+)\/?$/;

function Route({ me, path }: { me: Me; path: string }) {
  const pathname = path.split("?")[0]!;
  if (pathname === "/") return <Overview me={me} />;
  if (pathname === "/users" || pathname === "/users/") return <Users me={me} />;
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
