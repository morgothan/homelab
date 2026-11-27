import { Loading } from "solid-js";
import "./styles.css";
import { Router } from "./router";
import Header from "./components/Header";

/** App frame: masthead/nav stay mounted across route changes. */
export default function App() {
  return (
    <Router>
      {(props) => (
        <>
          <Header />
          <Loading fallback={<main class="reader-loading">Loading…</main>}>
            <main class="reader-main">{props.children}</main>
          </Loading>
        </>
      )}
    </Router>
  );
}
