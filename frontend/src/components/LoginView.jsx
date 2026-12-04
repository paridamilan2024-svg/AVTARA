import React, { useState } from 'react';
import { apiFetch, saveSession } from '../api';
import { BrandLogo } from './Logos';

export default function LoginView({ onAuthenticated }) {
  const [mode, setMode] = useState('login');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [company, setCompany] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  const handleSubmit = async (e) => {
    e.preventDefault();
    setLoading(true);
    setError('');
    try {
      const endpoint = mode === 'login' ? '/api/auth/login' : '/api/auth/signup';
      const body =
        mode === 'login'
          ? { email, password }
          : { email, password, company };
      const res = await apiFetch(endpoint, {
        method: 'POST',
        body: JSON.stringify(body),
      });
      saveSession({
        token: res.token || res.access_token,
        org_id: res.org_id || res.org?.id,
        email: res.email || email,
      });
      onAuthenticated({
        email: res.email || email,
        role: res.role || 'owner',
        org_id: res.org_id || res.org?.id,
      });
    } catch (err) {
      setError(err.message || 'Authentication failed.');
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="login-page">
      <div className="login-card">
        <div className="login-logo">
          <BrandLogo size={36} />
        </div>
        <h1 className="login-title">
          {mode === 'login' ? 'Welcome back' : 'Create your workspace'}
        </h1>
        <p className="login-sub">
          {mode === 'login'
            ? 'Sign in to AVTARA to chat with Alex and manage company connectors.'
            : 'Start using AVTARA with your company tools and AI skills.'}
        </p>

        {error && <div className="login-error">{error}</div>}

        <form onSubmit={handleSubmit} className="login-form">
          {mode === 'signup' && (
            <label className="field">
              <span>Company name</span>
              <input
                type="text"
                placeholder="Acme Corp"
                value={company}
                onChange={(e) => setCompany(e.target.value)}
              />
            </label>
          )}
          <label className="field">
            <span>Email address</span>
            <input
              type="email"
              required
              autoComplete="email"
              placeholder="you@company.com"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
            />
          </label>
          <label className="field">
            <span>Password</span>
            <input
              type="password"
              required
              autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
              placeholder="••••••••"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
          </label>
          <button type="submit" className="btn-primary btn-full" disabled={loading}>
            {loading ? 'Please wait...' : mode === 'login' ? 'Continue' : 'Create account'}
          </button>
        </form>

        <div className="login-switch">
          {mode === 'login' ? (
            <>
              Don&apos;t have an account?{' '}
              <button type="button" className="link-btn" onClick={() => setMode('signup')}>
                Sign up
              </button>
            </>
          ) : (
            <>
              Already have an account?{' '}
              <button type="button" className="link-btn" onClick={() => setMode('login')}>
                Sign in
              </button>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
