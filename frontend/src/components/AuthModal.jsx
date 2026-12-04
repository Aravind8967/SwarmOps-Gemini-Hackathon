import React, { useState } from 'react';
import { ShieldAlert, User, Lock, Briefcase, Sparkles } from 'lucide-react';

export default function AuthModal({ onLogin }) {
  const [isSignUp, setIsSignUp] = useState(false);
  const [userName, setUserName] = useState('');
  const [password, setPassword] = useState('');
  const [userRole, setUserRole] = useState('Engineer');
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);

  const handleSubmit = async (e) => {
    e.preventDefault();
    setError('');

    if (!userName.trim() || !password.trim()) {
      setError('Please fill in all required fields.');
      return;
    }

    setLoading(true);
    try {
      const endpoint = isSignUp ? '/api/auth/signup' : '/api/auth/login';
      const bodyData = isSignUp
        ? { user_name: userName.trim(), user_role: userRole, user_pass: password }
        : { user_name: userName.trim(), password: password };

      const res = await fetch(endpoint, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(bodyData),
      });

      const data = await res.json();
      if (!res.ok) {
        throw new Error(data.detail || 'Authentication failed');
      }
      onLogin(data.user, { startTour: false });
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  };

  const handleDemoLogin = async () => {
    setError('');
    setLoading(true);
    try {
      const res = await fetch('/api/auth/demo', { method: 'POST' });
      const data = await res.json();
      if (!res.ok) {
        throw new Error(data.detail || 'Demo login failed');
      }
      onLogin(data.user, { startTour: true });
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="auth-container">
      <div className="auth-card">
        <div style={{ display: 'flex', justifyContent: 'center', marginBottom: '16px' }}>
          <div className="brand-logo" style={{ width: '48px', height: '48px' }}>
            <ShieldAlert size={28} />
          </div>
        </div>

        <h1 className="auth-title">SwarmOps Voice AI</h1>
        <p className="auth-subtitle">
          {isSignUp
            ? 'Create an account for Incident AI'
            : 'Vertex AI (asia-south1) Incident Operations'}
        </p>

        {/* One-Click Demo Reviewer Login */}
        <button
          type="button"
          className="btn-demo-login"
          onClick={handleDemoLogin}
          disabled={loading}
        >
          <Sparkles size={16} />
          <span>Demo Reviewer Login (Instant + Guided Tour)</span>
        </button>

        <div className="auth-divider">
          <span>or sign in with credentials</span>
        </div>

        {error && <div className="error-banner">{error}</div>}

        <form onSubmit={handleSubmit} className="auth-form">
          <div className="form-group">
            <label className="form-label">Username</label>
            <div className="input-wrapper">
              <User size={18} className="input-icon" />
              <input
                type="text"
                className="form-input"
                placeholder="Enter your username"
                value={userName}
                onChange={(e) => setUserName(e.target.value)}
                required
              />
            </div>
          </div>

          {isSignUp && (
            <div className="form-group">
              <label className="form-label">Role</label>
              <div className="input-wrapper">
                <Briefcase size={18} className="input-icon" />
                <input
                  type="text"
                  className="form-input"
                  placeholder="e.g. DevOps Engineer, Admin"
                  value={userRole}
                  onChange={(e) => setUserRole(e.target.value)}
                />
              </div>
            </div>
          )}

          <div className="form-group">
            <label className="form-label">Password</label>
            <div className="input-wrapper">
              <Lock size={18} className="input-icon" />
              <input
                type="password"
                className="form-input"
                placeholder="Enter password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                required
              />
            </div>
          </div>

          <button type="submit" className="btn-auth" disabled={loading}>
            {loading ? 'Processing...' : isSignUp ? 'Sign Up' : 'Log In'}
          </button>
        </form>

        <div className="auth-toggle">
          {isSignUp ? 'Already have an account?' : "Don't have an account?"}
          <span
            className="auth-toggle-link"
            onClick={() => {
              setIsSignUp(!isSignUp);
              setError('');
            }}
          >
            {isSignUp ? 'Log In' : 'Sign Up'}
          </span>
        </div>
      </div>
    </div>
  );
}
