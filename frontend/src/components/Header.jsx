import React, { useEffect, useRef, useState } from 'react';
import { ShieldAlert, LogOut, Compass, PlusCircle, Search } from 'lucide-react';

export default function Header({ user, onLogout, onStartTour, onCreateIncident, onSelectIncident }) {
  const [query, setQuery] = useState('');
  const [results, setResults] = useState([]);
  const [openDropdown, setOpenDropdown] = useState(false);
  const [searching, setSearching] = useState(false);
  const searchRef = useRef(null);

  useEffect(() => {
    const handleOutside = (e) => {
      if (searchRef.current && !searchRef.current.contains(e.target)) {
        setOpenDropdown(false);
      }
    };
    document.addEventListener('mousedown', handleOutside);
    return () => document.removeEventListener('mousedown', handleOutside);
  }, []);

  useEffect(() => {
    const trimmed = query.trim();
    if (!trimmed) {
      setResults([]);
      setOpenDropdown(false);
      return;
    }

    const timer = setTimeout(async () => {
      setSearching(true);
      try {
        const res = await fetch(`/api/incidents/search?q=${encodeURIComponent(trimmed)}&limit=8`);
        if (res.ok) {
          const data = await res.json();
          setResults(data.incidents || []);
          setOpenDropdown(true);
        }
      } catch (err) {
        console.error('Incident search failed:', err);
      } finally {
        setSearching(false);
      }
    }, 180);

    return () => clearTimeout(timer);
  }, [query]);

  const handleSubmit = async (e) => {
    e.preventDefault();
    const trimmed = query.trim();
    if (!trimmed) return;
    if (results.length > 0) {
      onSelectIncident?.(results[0].incident_id);
      setOpenDropdown(false);
      return;
    }
    try {
      const res = await fetch(`/api/incidents/search?q=${encodeURIComponent(trimmed)}&limit=1`);
      if (res.ok) {
        const data = await res.json();
        if (data.incidents && data.incidents.length > 0) {
          onSelectIncident?.(data.incidents[0].incident_id);
          setOpenDropdown(false);
        } else {
          setResults([]);
          setOpenDropdown(true);
        }
      }
    } catch {}
  };

  return (
    <header className="app-header">
      <div className="brand-section">
        <div className="brand-logo">
          <ShieldAlert size={22} />
        </div>
        <div className="brand-name">SwarmOps Incident AI</div>
      </div>

      {/* Incident Number Quick Search Bar */}
      <div className="header-search-wrap" ref={searchRef}>
        <form onSubmit={handleSubmit} className="header-search-form">
          <Search size={15} className="header-search-icon" />
          <input
            type="text"
            className="header-search-input"
            placeholder="Search Incident ID (e.g. INC20260465)..."
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onFocus={() => {
              if (query.trim()) setOpenDropdown(true);
            }}
          />
        </form>

        {openDropdown && (
          <div className="header-search-dropdown">
            {searching ? (
              <div className="search-empty">Searching...</div>
            ) : results.length === 0 ? (
              <div className="search-empty">No incident matching "{query}"</div>
            ) : (
              results.map((inc) => (
                <button
                  key={inc.incident_id}
                  type="button"
                  className="search-result-item"
                  onClick={() => {
                    onSelectIncident?.(inc.incident_id);
                    setOpenDropdown(false);
                    setQuery('');
                  }}
                >
                  <div className="search-res-top">
                    <span className="search-res-id">{inc.incident_id}</span>
                    <span className="search-res-state">{inc.state}</span>
                  </div>
                  <div className="search-res-desc">{inc.short_description}</div>
                </button>
              ))
            )}
          </div>
        )}
      </div>

      <div className="header-actions">
        <div className="status-pill">
          <div className="status-dot"></div>
          <span>Vertex AI · asia-south1</span>
        </div>

        {onCreateIncident && (
          <button
            className="btn-new-incident"
            onClick={onCreateIncident}
            title="Manually create a new incident ticket"
          >
            <PlusCircle size={15} />
            <span>New Incident</span>
          </button>
        )}

        {onStartTour && (
          <button className="btn-tour" onClick={onStartTour} title="Launch interactive component tour">
            <Compass size={15} />
            <span>Guided Tour</span>
          </button>
        )}

        {user && (
          <div className="user-badge">
            <div className="user-avatar">
              {user.user_name ? user.user_name[0].toUpperCase() : 'U'}
            </div>
            <div>
              <span style={{ fontWeight: 600 }}>{user.user_name}</span>
              <span style={{ fontSize: '0.75rem', color: '#9ca3af', marginLeft: '6px' }}>
                ({user.user_role || 'User'})
              </span>
            </div>
          </div>
        )}

        <button className="btn-logout" onClick={onLogout} title="Log out of session">
          <LogOut size={16} />
          <span>Logout</span>
        </button>
      </div>
    </header>
  );
}
