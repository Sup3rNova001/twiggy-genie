import type { ReactNode } from 'react'
import { BrowserRouter, Link, Navigate, NavLink, Route, Routes, useLocation } from 'react-router-dom'
import { AuthProvider, useAuth } from './lib/auth'
import { Brand, Icon } from './components/Icon'
import { AuthPage } from './pages/AuthPage'
import { ChatPage } from './pages/ChatPage'
import { GroupPage, GroupStartPage } from './pages/GroupPage'
import { ProfilePage } from './pages/ProfilePage'

function RequireAuth({ children }: { children: ReactNode }) {
  const { user, loading } = useAuth()
  const loc = useLocation()
  if (loading) return <div className="center muted">Loading…</div>
  if (!user) return <Navigate to="/login" state={{ from: `${loc.pathname}${loc.search}` }} replace />
  return <>{children}</>
}

function Header() {
  const { user, logout } = useAuth()
  if (!user) return null
  return (
    <header className="top">
      <div className="bar">
        <Link to="/">
          <Brand />
        </Link>
        <nav aria-label="Order">
          <NavLink to="/">
            <Icon name="chat" size={18} />
            Chat
          </NavLink>
          <NavLink to="/group">
            <Icon name="people" size={18} />
            Group order
          </NavLink>
        </nav>
        <div className="row gap account">
          <NavLink to="/profile" aria-label={`Profile, ${user.profile.city}`} title="Edit profile">
            <span className="city">
              <Icon name="pin" size={17} />
              {user.profile.city}
            </span>
            <span className="avatar">{(user.name.trim() || user.email).slice(0, 1).toUpperCase()}</span>
          </NavLink>
          <button className="icon" aria-label="Log out" title="Log out" onClick={logout}>
            <Icon name="logout" size={18} />
          </button>
        </div>
      </div>
    </header>
  )
}

function LoginRoute() {
  const loc = useLocation()
  const from = (loc.state as { from?: string } | null)?.from ?? '/'
  return <AuthPage from={from} />
}

export default function App() {
  return (
    <AuthProvider>
      <BrowserRouter>
        <a className="skip" href="#main">
          Skip to content
        </a>
        <Header />
        <main id="main">
          <Routes>
            <Route path="/login" element={<LoginRoute />} />
            <Route
              path="/"
              element={
                <RequireAuth>
                  <ChatPage />
                </RequireAuth>
              }
            />
            <Route
              path="/c/:threadId"
              element={
                <RequireAuth>
                  <ChatPage />
                </RequireAuth>
              }
            />
            <Route
              path="/profile"
              element={
                <RequireAuth>
                  <ProfilePage />
                </RequireAuth>
              }
            />
            <Route
              path="/group"
              element={
                <RequireAuth>
                  <GroupStartPage />
                </RequireAuth>
              }
            />
            <Route
              path="/group/:code"
              element={
                <RequireAuth>
                  <GroupPage />
                </RequireAuth>
              }
            />
            <Route path="*" element={<Navigate to="/" replace />} />
          </Routes>
        </main>
      </BrowserRouter>
    </AuthProvider>
  )
}
