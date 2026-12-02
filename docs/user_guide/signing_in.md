# Signing in and sessions

## How long you stay signed in

A sign-in lasts 12 hours by default (`SESSION_COOKIE_AGE`, see
[environment variables](../installation/vars.md)). Closing the browser also signs
you out unless `SESSION_EXPIRE_AT_BROWSER_CLOSE` is turned off. Using the site
doesn't extend the session: it ends 12 hours after you signed in.

## When your session ends

If your session ends while a page is open, CHAOTICA covers the page with a
**You've been signed out** prompt. Nothing behind it can be used.

- **Sign in again** takes you to the sign-in page. Once you've signed in, you come
  back to the page you were on. This also works with **Sign in with Microsoft**.
- Anything you hadn't saved on that page is lost, so it will need entering again.
- If you signed in again in another tab, coming back to this tab reloads it.

The prompt appears as soon as the page notices the session has gone. That
happens:

- when the page next talks to the server, for example the notification count,
  which updates at least every five minutes;
- when you come back to the tab after a minute or more away;
- at the moment the session was due to end.

Once you're signed out, the page stops asking for notifications and schedule
updates, so it doesn't fill the server logs with failed requests.

## For developers

The prompt is `app/templates/js/session.js`, included from `base.html` on every
signed-in page. It confirms each sign of expiry against `GET /auth/session/`
before acting. That endpoint returns `401` when signed out, or
`{"authenticated": true, "expires_in": <seconds>}` when signed in. Checking it
never extends the session.

Signs of expiry it watches for:

- any jQuery request answered `401`;
- any `fetch()` answered `401`, redirected to the login page, or failing outright,
  because SSO auto-login redirects off-site;
- a WebSocket closed with code `4401`. Sockets opened while signed out are closed
  with `4401` rather than refused, so the browser can tell this apart from a
  dropped connection. Call `Chaotica.checkSession()` from the socket's `onclose`.

Code that polls or reconnects should stop once signed out. It can listen for the
`chaotica:session-expired` event on `document`, or check
`Chaotica.sessionIsExpired` before each run. A request's own error handler can
skip its message for a `401`, because the prompt takes over.
