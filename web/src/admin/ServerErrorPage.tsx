// The netops server error page: the shared card with netops.css, as design/mockups/netops-state-error.html
// loads it. A separate chunk, so the sign in page still never loads netops.css.
import "../shared/styles/netops.css";
import { ServerError } from "../shared/ui/States";

export default function ServerErrorPage() {
  return <ServerError title="Cradle could not load, netops" />;
}
