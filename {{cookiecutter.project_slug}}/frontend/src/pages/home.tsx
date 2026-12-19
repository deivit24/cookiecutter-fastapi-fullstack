import { Link } from "../router";

// Placeholder until the chat UI lands: shows who is signed in, or where to sign in.
export function Home({ username }: { username: string | null }) {
  if (!username) {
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
  return (
    <section>
      <h1>Hi, {username}</h1>
      <p className="muted">The chat interface is coming soon.</p>
    </section>
  );
}
