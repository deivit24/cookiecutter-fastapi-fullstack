import { Link } from "react-router";

// Shown at "/" to visitors who are not signed in. Signed-in users get the chat there.
export function Home() {
  return (
    <section>
      <h1>Welcome</h1>
      <p className="muted">
        <Link to="/login">Log in</Link> or <Link to="/register">create an account</Link> to start
        chatting.
      </p>
    </section>
  );
}
