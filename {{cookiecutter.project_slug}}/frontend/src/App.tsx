import { useEffect, useState } from "react";
import { api, isLoggedIn, logout, onAuthChange, type User } from "./api";
import { ForgotPassword, Login, Register, ResetPassword, VerifyEmail } from "./pages/auth";
import { Home } from "./pages/home";
import { Link, navigate, usePath } from "./router";

const routes: Record<string, () => React.JSX.Element> = {
  "/login": Login,
  "/register": Register,
  "/verify-email": VerifyEmail,
  "/forgot-password": ForgotPassword,
  "/reset-password": ResetPassword,
};

export function App() {
  const path = usePath();
  const [user, setUser] = useState<User | null>(null);

  useEffect(() => {
    const load = () =>
      isLoggedIn()
        ? api<User>("/users/me").then(setUser, () => setUser(null))
        : setUser(null);
    load();
    return onAuthChange(load);
  }, []);

  const Page = routes[path] ?? NotFound;
  return (
    <>
      <header className="topbar">
        <Link to="/">
          <strong>AI Chat</strong>
        </Link>
        <nav>
          {user ? (
            <>
              <span className="muted">{user.username}</span>
              <button className="link" onClick={() => logout().then(() => navigate("/"))}>
                Log out
              </button>
            </>
          ) : (
            <>
              <Link to="/login">Log in</Link>
              <Link to="/register">Sign up</Link>
            </>
          )}
        </nav>
      </header>
      <main>
        {path === "/" ? <Home username={user?.username ?? null} /> : <Page />}
      </main>
    </>
  );
}

function NotFound() {
  return <h1>Page not found</h1>;
}
