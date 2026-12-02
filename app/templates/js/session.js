// Session expiry: when the server says this browser is signed out, cover the
// page with a "sign in again" prompt that returns to this page, and tell
// pollers and sockets to stop (they listen for 'chaotica:session-expired' or
// check Chaotica.sessionIsExpired).
//
// Signs of expiry, each confirmed against auth/session/ before acting so a
// stray 401 can't sign anyone out:
//   - a jQuery request answered 401 (AjaxLoginRedirect401Middleware, DRF);
//   - a fetch() answered 401 or redirected to the login page;
//   - a socket closed with 4401 (Chaotica.checkSession() from its onclose);
//   - the tab regaining focus after a while, or the session's end time passing.
(function () {
    var LOGIN_URL = '{% url "login" %}';
    var STATUS_URL = '{% url "session_status" %}';
    var LOGIN_PATH = new URL(LOGIN_URL, location.origin).pathname;
    var RECHECK_AFTER_MS = 60 * 1000;
    var MAX_TIMER_MS = 6 * 60 * 60 * 1000;

    var nativeFetch = window.fetch ? window.fetch.bind(window) : null;
    var expired = false;
    var probing = null;
    var lastProbe = 0;
    var endTimer = null;

    window.Chaotica = window.Chaotica || {};
    window.Chaotica.sessionIsExpired = false;

    function loginHref() {
        var next = location.pathname + location.search;
        return LOGIN_URL + '?' + new URLSearchParams({ next: next }).toString();
    }

    function sameOrigin(url) {
        try { return new URL(url, location.href).origin === location.origin; }
        catch (e) { return false; }
    }

    function looksSignedOut(response) {
        if (!response || !sameOrigin(response.url || location.href)) return false;
        if (response.status === 401) return true;
        return response.redirected && new URL(response.url).pathname === LOGIN_PATH;
    }

    // Resolves 'in', 'out' or 'unknown' (offline, server error, maintenance).
    function probe() {
        if (!nativeFetch) return Promise.resolve('unknown');
        if (probing) return probing;
        lastProbe = Date.now();
        probing = nativeFetch(STATUS_URL, {
            credentials: 'same-origin',
            cache: 'no-store',
            headers: { 'Accept': 'application/json', 'X-Requested-With': 'XMLHttpRequest' }
        }).then(function (response) {
            if (response.status === 401) return 'out';
            if (!response.ok || response.redirected) return 'unknown';
            return response.json().then(function (data) {
                scheduleEndCheck(data && data.expires_in);
                return 'in';
            }, function () { return 'unknown'; });
        }).catch(function () {
            return 'unknown';
        }).then(function (state) {
            probing = null;
            return state;
        });
        return probing;
    }

    // Check again just after the session is due to end.
    function scheduleEndCheck(seconds) {
        clearTimeout(endTimer);
        if (typeof seconds !== 'number') return;
        var ms = Math.min(Math.max((seconds + 2) * 1000, 15000), MAX_TIMER_MS);
        endTimer = setTimeout(checkSession, ms);
    }

    function checkSession() {
        if (expired) return Promise.resolve(false);
        return probe().then(function (state) {
            if (state === 'out') sessionExpired();
            return state !== 'out';
        });
    }

    function showPrompt() {
        var wrap = document.createElement('div');
        wrap.id = 'session-expired';
        // Styled inline, not in chaotica.css: a browser holding a cached
        // stylesheet would otherwise drop the prompt in at the page bottom.
        wrap.style.cssText =
            'position:fixed;inset:0;z-index:2100;display:flex;align-items:center;' +
            'justify-content:center;padding:1rem;background:rgba(0,0,0,.55);' +
            'backdrop-filter:blur(3px);-webkit-backdrop-filter:blur(3px);';
        wrap.setAttribute('role', 'alertdialog');
        wrap.setAttribute('aria-modal', 'true');
        wrap.setAttribute('aria-labelledby', 'session-expired-title');
        wrap.setAttribute('aria-describedby', 'session-expired-text');
        wrap.innerHTML =
            '<div class="card shadow-lg" style="width:100%;max-width:24rem">' +
              '<div class="card-body p-4 text-center">' +
                '<span class="fas fa-lock fs-5 text-warning mb-3 d-block" aria-hidden="true"></span>' +
                '<h5 class="mb-2" id="session-expired-title">You’ve been signed out</h5>' +
                '<p class="fs-9 text-body-tertiary mb-4" id="session-expired-text">' +
                  'Your session has ended. Sign in again and you’ll come back to this page. ' +
                  'Anything you hadn’t saved here will need entering again.' +
                '</p>' +
                '<a class="btn btn-primary w-100" id="session-expired-signin"></a>' +
              '</div>' +
            '</div>';
        var button = wrap.querySelector('#session-expired-signin');
        button.textContent = 'Sign in again';
        button.href = loginHref();

        // Nothing behind the prompt can be used any more.
        Array.prototype.forEach.call(document.body.children, function (el) {
            el.inert = true;
        });
        if (window.Swal && Swal.isVisible && Swal.isVisible()) Swal.close();
        document.body.appendChild(wrap);
        button.focus({ preventScroll: true });
    }

    function sessionExpired() {
        if (expired) return;
        expired = true;
        window.Chaotica.sessionIsExpired = true;
        clearTimeout(endTimer);
        document.dispatchEvent(new CustomEvent('chaotica:session-expired'));
        showPrompt();
    }

    window.Chaotica.checkSession = checkSession;
    window.Chaotica.sessionExpired = sessionExpired;

    // jQuery: global handler runs after each request's own error callback.
    $(document).ajaxError(function (event, xhr, settings) {
        if (xhr.status === 401 && !settings.crossDomain) checkSession();
    });

    // fetch(): watched, never altered; callers get the same response or error.
    // A signed-out fetch either lands on the login page or, with SSO
    // auto-login, is redirected off-site and rejects, so a failure prompts a
    // check too (throttled; offline reads as 'unknown', never signed out).
    if (nativeFetch) {
        window.fetch = function (input) {
            var url = (window.Request && input instanceof Request) ? input.url : String(input || '');
            return nativeFetch.apply(null, arguments).then(function (response) {
                if (!expired && looksSignedOut(response)) checkSession();
                return response;
            }, function (error) {
                if (!expired && sameOrigin(url) && !(error && error.name === 'AbortError') &&
                        Date.now() - lastProbe > 10000) {
                    checkSession();
                }
                throw error;
            });
        };
    }

    // Back on the tab after a while: still signed in? If the prompt is up and
    // they've signed in again in another tab, reload to pick that up.
    document.addEventListener('visibilitychange', function () {
        if (document.hidden) return;
        if (expired) {
            probe().then(function (state) { if (state === 'in') location.reload(); });
        } else if (Date.now() - lastProbe > RECHECK_AFTER_MS) {
            checkSession();
        }
    });

    // Learn when this session ends, once the page has settled.
    setTimeout(function () { if (!expired) checkSession(); }, 30000);
})();
