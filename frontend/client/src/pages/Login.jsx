import { useEffect, useRef, useState } from 'react';
import Icon from '../icons/Icon.jsx';
import { useAuth } from '../auth/AuthContext.jsx';
import { post } from '../api.js';

/**
 * Sign in, and create an account.
 *
 * There are exactly two honest ways for a new account to exist in a
 * multi-tenant system, and both are here: open a new pharmacy and become its
 * owner, or join an existing one with a code its owner generated. What is
 * deliberately *not* offered is a "pick your pharmacy" dropdown - that would
 * hand the tenant boundary away at the front door.
 */
export default function Login() {
  const { login, signup, signupWithInvite, authConfig } = useAuth();
  const [tab, setTab] = useState('signin');

  return (
    <div className="login-screen">
      <div className="lcard">
        <div className="lmark">
          <div className="ltile">
            <Icon name="shield" />
          </div>
          <div>
            <b>RecallReach</b>
            <span>REGULATORY WORKSPACE</span>
          </div>
        </div>

        <div className="ltabs" role="tablist">
          <button
            id="tabSignin"
            type="button"
            role="tab"
            aria-selected={tab === 'signin'}
            className={`ltab${tab === 'signin' ? ' on' : ''}`}
            onClick={() => setTab('signin')}
          >
            Sign in
          </button>
          <button
            id="tabSignup"
            type="button"
            role="tab"
            aria-selected={tab === 'signup'}
            className={`ltab${tab === 'signup' ? ' on' : ''}`}
            onClick={() => setTab('signup')}
          >
            Create account
          </button>
        </div>

        {authConfig.google && (
          <>
            <button
              type="button"
              className="gbtn"
              onClick={() => {
                window.location.href = '/api/auth/google/start?next=/';
              }}
            >
              <GoogleMark /> Continue with Google
            </button>
            <div className="orsep">or use an email address</div>
          </>
        )}

        {tab === 'signin' ? (
          <SignInPane login={login} supabase={authConfig.supabase} />
        ) : (
          <SignUpPane signup={signup} signupWithInvite={signupWithInvite} />
        )}
      </div>
    </div>
  );
}

/* ── sign in ──────────────────────────────────────────────────────────── */

function SignInPane({ login, supabase }) {
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  // Eight failed sign-ins lock the account for fifteen minutes. That is right
  // against a script and wrong for a person who mistypes once and then clicks
  // six more times because nothing seemed to happen - which is how the first
  // real user locked themselves out. A short cooldown makes the budget hard to
  // spend by accident, and is no defence at all to a script, which simply waits.
  const [cooldown, setCooldown] = useState(0);
  const timer = useRef(null);

  useEffect(() => {
    if (cooldown <= 0) return undefined;
    timer.current = setTimeout(() => setCooldown((c) => c - 1), 1000);
    return () => clearTimeout(timer.current);
  }, [cooldown]);

  const submit = async (e) => {
    e.preventDefault();
    if (busy || cooldown > 0) return;
    setBusy(true);
    setError('');
    try {
      await login(email, password);
    } catch (err) {
      setError(err.message);
      setCooldown(3);
    } finally {
      setBusy(false);
    }
  };

  return (
    <form id="loginForm" className="lpane on" onSubmit={submit}>
      <label htmlFor="email">EMAIL</label>
      <input
        id="email"
        type="email"
        autoComplete="username"
        required
        placeholder="you@pharmacy.in"
        value={email}
        onChange={(e) => setEmail(e.target.value)}
      />

      <label htmlFor="password">PASSWORD</label>
      <input
        id="password"
        type="password"
        autoComplete="current-password"
        required
        placeholder="••••••••"
        value={password}
        onChange={(e) => setPassword(e.target.value)}
      />

      <button className="go" id="loginBtn" type="submit" disabled={busy || cooldown > 0}>
        {busy ? <span className="spin" /> : cooldown > 0 ? `Try again in ${cooldown}` : 'Sign in'}
      </button>
      <div className="lerr" id="loginErr">{error}</div>

      <div className="lhint">
        {supabase
          ? 'Supabase Auth is configured. API clients may also present a Supabase access token as a Bearer header.'
          : 'No account yet? Create account opens a new pharmacy in seconds.'}
      </div>
    </form>
  );
}

/* ── create account ───────────────────────────────────────────────────── */

function SignUpPane({ signup, signupWithInvite }) {
  const [mode, setMode] = useState('new');
  const [f, setF] = useState({
    name: '', email: '', password: '', confirm: '',
    pharmacy_name: '', city: '', invite_code: '',
  });
  const [strength, setStrength] = useState({ score: 0, label: '', problem: null });
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const last = useRef('');
  const errRef = useRef(null);

  /* The create-account card is longer than a laptop screen, so a message
     appended near the button can land below the fold. Bring it to the eye. */
  useEffect(() => {
    if (error && errRef.current) {
      errRef.current.scrollIntoView({ block: 'center', behavior: 'smooth' });
    }
  }, [error]);

  const set = (k) => (e) => setF((p) => ({ ...p, [k]: e.target.value }));

  // Codes are grouped for reading aloud over a phone; accept them typed any way.
  const setCode = (e) => {
    const raw = e.target.value.toUpperCase().replace(/[^A-Z0-9]/g, '').slice(0, 12);
    setF((p) => ({ ...p, invite_code: raw.replace(/(.{4})(?=.)/g, '$1-') }));
  };

  /* Strength is scored on the server, so the bar the user watches and the rule
     that actually refuses the password can never disagree. */
  useEffect(() => {
    const pw = f.password;
    if (!pw) {
      setStrength({ score: 0, label: '', problem: null });
      return undefined;
    }
    const t = setTimeout(async () => {
      if (pw === last.current) return;
      last.current = pw;
      try {
        setStrength(await post('/api/auth/password-check', {
          password: pw, email: f.email, name: f.name,
        }));
      } catch {
        /* the submit path validates anyway */
      }
    }, 450);
    return () => clearTimeout(t);
  }, [f.password, f.email, f.name]);

  const submit = async (e) => {
    e.preventDefault();
    setError('');
    if (f.password !== f.confirm) {
      setError('The two passwords do not match.');
      return;
    }
    if (mode === 'join' && !f.invite_code) {
      setError('Enter your invite code.');
      return;
    }
    if (mode === 'new' && !f.pharmacy_name.trim()) {
      setError('Enter the pharmacy name.');
      return;
    }
    setBusy(true);
    try {
      if (mode === 'join') {
        await signupWithInvite(f.email, f.password, f.name, f.invite_code);
      } else {
        await signup(f.email, f.password, f.name, f.pharmacy_name, f.city);
      }
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <form id="signupForm" className="lpane on" onSubmit={submit}>
      <div className="lseg" role="tablist">
        <button
          type="button"
          id="segNew"
          className={`lsegb${mode === 'new' ? ' on' : ''}`}
          onClick={() => setMode('new')}
        >
          Open a new pharmacy
        </button>
        <button
          type="button"
          id="segJoin"
          className={`lsegb${mode === 'join' ? ' on' : ''}`}
          onClick={() => setMode('join')}
        >
          I have an invite code
        </button>
      </div>

      {mode === 'join' ? (
        <div className="lgroup on" id="joinBlock">
          <label htmlFor="suCode">INVITE CODE</label>
          <input
            id="suCode"
            className="mono"
            autoComplete="off"
            spellCheck="false"
            maxLength={14}
            placeholder="ABCD-EFGH-JKMN"
            value={f.invite_code}
            onChange={setCode}
          />
          <p className="lnote">
            Ask the pharmacy owner to generate one from <b>Settings</b>. Each code works once.
          </p>
        </div>
      ) : (
        <div className="lgroup on" id="newBlock">
          <label htmlFor="suShop">PHARMACY NAME</label>
          <input
            id="suShop"
            autoComplete="organization"
            placeholder="Shree Medical Stores"
            value={f.pharmacy_name}
            onChange={set('pharmacy_name')}
          />
          <label htmlFor="suCity">CITY</label>
          <input
            id="suCity"
            autoComplete="address-level2"
            placeholder="Pune, Maharashtra"
            value={f.city}
            onChange={set('city')}
          />
        </div>
      )}

      <label htmlFor="suName">YOUR FULL NAME</label>
      <input id="suName" autoComplete="name" required placeholder="Aryan Raut"
        value={f.name} onChange={set('name')} />

      <label htmlFor="suEmail">EMAIL</label>
      <input id="suEmail" type="email" autoComplete="username" required
        placeholder="you@pharmacy.in" value={f.email} onChange={set('email')} />

      <label htmlFor="suPass">PASSWORD</label>
      <input id="suPass" type="password" autoComplete="new-password" required
        placeholder="at least 10 characters" value={f.password} onChange={set('password')} />
      <div className="pwmeter">
        <div className="pwbar">
          <i id="pwFill" className={strength.score ? `s${strength.score}` : ''} />
        </div>
        <span id="pwLabel">{strength.label || '—'}</span>
      </div>
      {/* The server returns the exact reason it would refuse this password.
          Showing it here means the user learns before pressing the button. */}
      <div className="pwhint" id="pwHint">{strength.problem || ''}</div>

      <label htmlFor="suPass2">CONFIRM PASSWORD</label>
      <input id="suPass2" type="password" autoComplete="new-password" required
        placeholder="type it again" value={f.confirm} onChange={set('confirm')} />

      <button className="go" id="signupBtn" type="submit" disabled={busy}>
        {busy ? <span className="spin" /> : 'Create account'}
      </button>
      <div className="lerr" id="signupErr" ref={errRef}>{error}</div>
      <div className="lhint">
        Your stock register is private to your pharmacy. Nobody else — including other
        RecallReach users — can see it.
      </div>
    </form>
  );
}

function GoogleMark() {
  return (
    <svg viewBox="0 0 18 18" width="17" height="17" aria-hidden="true">
      <path fill="#4285F4" d="M17.6 9.2c0-.6-.05-1.2-.15-1.8H9v3.4h4.8a4.1 4.1 0 0 1-1.8 2.7v2.2h2.9c1.7-1.6 2.7-3.9 2.7-6.5z" />
      <path fill="#34A853" d="M9 18c2.4 0 4.5-.8 6-2.2l-2.9-2.2c-.8.5-1.8.9-3.1.9-2.4 0-4.4-1.6-5.1-3.8H.9v2.3A9 9 0 0 0 9 18z" />
      <path fill="#FBBC05" d="M3.9 10.7a5.4 5.4 0 0 1 0-3.4V5H.9a9 9 0 0 0 0 8l3-2.3z" />
      <path fill="#EA4335" d="M9 3.6c1.3 0 2.5.5 3.4 1.3l2.6-2.6A9 9 0 0 0 .9 5l3 2.3C4.6 5.2 6.6 3.6 9 3.6z" />
    </svg>
  );
}
