import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { Link, NavLink, Outlet, Route, Routes, useMatch, useNavigate } from "react-router";
import { isLoggedIn, logout, onAuthChange } from "./api";
import { ForgotPassword, Login, Register, ResetPassword, VerifyEmail } from "./pages/auth";
import { Chat } from "./pages/chat";
import { DocumentsTab } from "./pages/documents";
import { Home } from "./pages/home";
import { AcceptInvite } from "./pages/invite";
import { MembersTab, SettingsTab, WorkspaceLayout, WorkspaceList } from "./pages/workspaces";
import { useMe } from "./queries";

export function App() {
  const loggedIn = useLoggedIn();
  const me = useMe(loggedIn);
  const navigate = useNavigate();
  const user = loggedIn ? me.data : undefined;

  // Signed-in pages fall back to the welcome page for visitors.
  const signedIn = (page: React.JSX.Element) => (loggedIn ? page : <Home />);
  return (
    <>
      <header className="topbar">
        <nav>
          <Link to="/">
            <strong>AI Chat</strong>
          </Link>
          {user && (
            <>
              <NavLink to="/" end>
                Chat
              </NavLink>
              <NavLink to="/w">Workspaces</NavLink>
            </>
          )}
        </nav>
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
      <Routes>
        {/* One layout for "/" (a new chat) and "/c/:id", so the first message's redirect to
            /c/<id> keeps the same Chat (and its open stream) mounted. */}
        <Route element={signedIn(<ChatRoute />)}>
          <Route index element={null} />
          <Route path="c/:id" element={null} />
        </Route>
        <Route element={<Page />}>
          <Route path="/w" element={signedIn(<WorkspaceList />)} />
          <Route path="/w/:id" element={signedIn(<WorkspaceLayout />)}>
            <Route index element={<DocumentsTab />} />
            <Route path="members" element={<MembersTab />} />
            <Route path="settings" element={<SettingsTab />} />
          </Route>
          <Route path="/invite" element={<AcceptInvite />} />
          <Route path="/login" element={<Login />} />
          <Route path="/register" element={<Register />} />
          <Route path="/verify-email" element={<VerifyEmail />} />
          <Route path="/forgot-password" element={<ForgotPassword />} />
          <Route path="/reset-password" element={<ResetPassword />} />
          <Route path="*" element={<h1>Page not found</h1>} />
        </Route>
      </Routes>
    </>
  );
}

function ChatRoute() {
  const match = useMatch("/c/:id");
  return (
    <main className="full">
      <Chat conversationId={match?.params.id ?? null} />
    </main>
  );
}

function Page() {
  return (
    <main>
      <Outlet />
    </main>
  );
}

// Tracks login and logout (not token refreshes), and drops the old user's cached data.
function useLoggedIn(): boolean {
  const queryClient = useQueryClient();
  const [loggedIn, setLoggedIn] = useState(isLoggedIn());
  const previous = useRef(loggedIn);
  useEffect(
    () =>
      onAuthChange(() => {
        const now = isLoggedIn();
        if (now !== previous.current) {
          previous.current = now;
          queryClient.removeQueries();
          setLoggedIn(now);
        }
      }),
    [queryClient],
  );
  return loggedIn;
}
