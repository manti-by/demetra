import { useState, useCallback, useMemo } from "react";
import { Link } from "react-router-dom";
import { useTheme } from "../contexts/ThemeContext";
import type { User } from "../services/api";

interface HeaderProps {
  user: User | null;
  onLogout: () => void | Promise<void>;
  onOpenSettings?: () => void;
  onOpenSharedEnv?: () => void;
  onOpenSessionLog?: () => void;
  onShowSessions?: () => void;
}

const LOGOUT_ICON = (
  <svg
    width="16"
    height="16"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    strokeWidth="2"
  >
    <path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4" />
    <polyline points="16,17 21,12 16,7" />
    <line x1="21" y1="12" x2="9" y2="12" />
  </svg>
);

const SETTINGS_ICON = (
  <svg
    width="16"
    height="16"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    strokeWidth="2"
  >
    <circle cx="12" cy="12" r="3" />
    <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1 0 2.83 2 2 0 0 1-2.83 0l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-2 2 2 2 0 0 1-2-2v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83 0 2 2 0 0 1 0-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1-2-2 2 2 0 0 1 2-2h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 0-2.83 2 2 0 0 1 2.83 0l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 2-2 2 2 0 0 1 2 2v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 0 2 2 0 0 1 0 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 2 2 2 2 0 0 1-2 2h-.09a1.65 1.65 0 0 0-1.51 1z" />
  </svg>
);

const MOON_ICON = (
  <svg
    width="15"
    height="15"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    strokeWidth="2"
  >
    <path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z" />
  </svg>
);

const SUN_ICON = (
  <svg
    width="15"
    height="15"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    strokeWidth="2"
  >
    <circle cx="12" cy="12" r="5" />
    <line x1="12" y1="1" x2="12" y2="3" />
    <line x1="12" y1="21" x2="12" y2="23" />
    <line x1="4.22" y1="4.22" x2="5.64" y2="5.64" />
    <line x1="18.36" y1="18.36" x2="19.78" y2="19.78" />
    <line x1="1" y1="12" x2="3" y2="12" />
    <line x1="21" y1="12" x2="23" y2="12" />
    <line x1="4.22" y1="19.78" x2="5.64" y2="18.36" />
    <line x1="18.36" y1="5.64" x2="19.78" y2="4.22" />
  </svg>
);

const BurgerIcon = () => (
  <span className="burger-icon">
    <span />
    <span />
    <span />
  </span>
);

const SESSIONS_ICON = (
  <svg
    width="16"
    height="16"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    strokeWidth="2"
    strokeLinecap="round"
  >
    <line x1="8" y1="6" x2="21" y2="6" />
    <line x1="8" y1="12" x2="21" y2="12" />
    <line x1="8" y1="18" x2="21" y2="18" />
    <line x1="3" y1="6" x2="3.01" y2="6" />
    <line x1="3" y1="12" x2="3.01" y2="12" />
    <line x1="3" y1="18" x2="3.01" y2="18" />
  </svg>
);

const LOG_ICON = (
  <svg
    width="16"
    height="16"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    strokeWidth="2"
    strokeLinecap="round"
    strokeLinejoin="round"
  >
    <polyline points="4,17 9,12 4,7" />
    <line x1="12" y1="17" x2="20" y2="17" />
  </svg>
);

export function Header({
  user,
  onLogout,
  onOpenSettings,
  onOpenSharedEnv,
  onOpenSessionLog,
  onShowSessions,
}: HeaderProps) {
  const [menuOpen, setMenuOpen] = useState(false);
  const { theme, toggleTheme } = useTheme();

  const handleLogout = useCallback(async () => {
    await onLogout();
  }, [onLogout]);

  const toggleMenu = useCallback(() => {
    setMenuOpen((prev) => !prev);
  }, []);

  const handleOpenSettings = useCallback(() => {
    setMenuOpen(false);
    onOpenSettings?.();
  }, [onOpenSettings]);

  const handleOpenSharedEnv = useCallback(() => {
    setMenuOpen(false);
    onOpenSharedEnv?.();
  }, [onOpenSharedEnv]);

  const handleOpenSessionLog = useCallback(() => {
    setMenuOpen(false);
    onOpenSessionLog?.();
  }, [onOpenSessionLog]);

  const handleShowSessions = useCallback(() => {
    setMenuOpen(false);
    onShowSessions?.();
  }, [onShowSessions]);

  const displayName = user?.github_username ?? user?.email ?? "User";
  const initial = useMemo(
    () => displayName.charAt(0).toUpperCase(),
    [displayName],
  );

  return (
    <header className="header">
      <div className="header-left">{user && <h1>Demetra</h1>}</div>
      <div className="header-right">
        {user && (
          <>
            <button
              className="theme-toggle"
              onClick={toggleTheme}
              aria-label={`Switch to ${theme === "dark" ? "light" : "dark"} mode`}
            >
              {theme === "dark" ? SUN_ICON : MOON_ICON}
            </button>
            <div className="user-info">
              <div className="user-avatar">{initial}</div>
              <span className="user-name">{displayName}</span>
            </div>
            <button
              className="burger-button"
              onClick={toggleMenu}
              aria-label="Menu"
            >
              <BurgerIcon />
            </button>
            {menuOpen && (
              <div className="burger-menu">
                {onShowSessions && (
                  <button className="mobile-nav" onClick={handleShowSessions}>
                    {SESSIONS_ICON}
                    Sessions
                  </button>
                )}
                {onOpenSessionLog && (
                  <button className="mobile-nav" onClick={handleOpenSessionLog}>
                    {LOG_ICON}
                    Session log
                  </button>
                )}
                {(onShowSessions || onOpenSessionLog) && (
                  <hr className="burger-menu-separator" />
                )}
                {onOpenSettings && (
                  <button onClick={handleOpenSettings}>
                    {SETTINGS_ICON}
                    Settings
                  </button>
                )}
                {onOpenSharedEnv && (
                  <button onClick={handleOpenSharedEnv}>
                    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                      <rect x="3" y="3" width="7" height="7" rx="1" />
                      <rect x="14" y="3" width="7" height="7" rx="1" />
                      <rect x="3" y="14" width="7" height="7" rx="1" />
                      <rect x="14" y="14" width="7" height="7" rx="1" />
                    </svg>
                    Shared environment
                  </button>
                )}
                <a
                  href="/rq/"
                  target="_blank"
                  rel="noopener noreferrer"
                  className="danger"
                >
                  <span className="empty-icon"></span>
                  RQ Dashboard
                </a>
                <Link to="/styleguide" onClick={() => setMenuOpen(false)}>
                  <span className="empty-icon"></span>
                  Style guide
                </Link>
                <button className="danger" onClick={handleLogout}>
                  {LOGOUT_ICON}
                  Logout
                </button>
              </div>
            )}
          </>
        )}
      </div>
    </header>
  );
}
