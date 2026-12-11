// Shared vis-timeline scheduler. Driven entirely by window.SCHEDULER_CONFIG so
// the same code serves the global, job-scoped and phase-scoped surfaces.
//   SCHEDULER_CONFIG = {
//     scope: 'global'|'job'|'phase',
//     changeDateUrl, changeCommentDateUrl,
//     createUrls: {assign_phase, assign_project, assign_internal, add_comment, clear},
//     createExtraParams: '',            // e.g. '&job=5&phase=12'
//     resetUrl: '',                     // filter "reset" target (global only)
//     cards: {util, userBreakdown, phaseStatus} | null,  // scoped analytics
//     v1: {schedule, resources, bounds, actions, deltas, scope,   // /api/v1/ feeds
//          shadeAvailable, availableColour},
//   }
(function () {
  var CFG = window.SCHEDULER_CONFIG || {};
  var createUrls = CFG.createUrls || {};
  var createExtraParams = CFG.createExtraParams || '';
  var readonly = !!CFG.readonly;   // no edit tools (detail tabs, or no scheduling rights)
  // Embedded preview inside a detail tab (bounded height, deferred fit). Full
  // scheduler pages that are read-only for this viewer pass embedded: false.
  var embedded = ('embedded' in CFG) ? !!CFG.embedded : readonly;
  // Job/phase views fade in "other" slots (commitments outside this job/phase) so
  // gaps can be trusted; on the global view, slots outside the job/phase/client/
  // project filters are faded the same way. The user can hide that noise — remembered
  // per browser on job/phase views, but always starting visible on the global view
  // so nobody lands on a silently-thinned schedule.
  var isGlobal = (CFG.scope === 'global');
  var showOthers = isGlobal || (localStorage.getItem('sched-show-others') !== '0');

  // Global view: does the current filter highlight any work?
  function focusFilterActive() {
    var p = new URLSearchParams(filterParams);
    return ['jobs', 'phases', 'clients', 'projects', 'service_categories'].some(function (k) {
      return p.getAll(k).some(function (v) { return !!v; });
    });
  }

  // Prominent "slots are hidden" banner (see vis_scheduler_toolbar.html).
  function paintHiddenBanner(hiddenCount) {
    var banner = document.getElementById('sched-hidden-banner');
    if (!banner) return;
    var on = !showOthers;
    banner.classList.toggle('d-none', !on);
    banner.classList.toggle('d-flex', on);
    var count = document.getElementById('sched-hidden-count');
    if (count && on) {
      var what = isGlobal ? 'outside your job/phase/client/project filters'
                          : "that aren't part of this job/phase";
      count.textContent = (hiddenCount == null ? 'Slots' : hiddenCount + ' slot' + (hiddenCount === 1 ? '' : 's')) +
        ' ' + what + (hiddenCount == null ? ' are' : (hiddenCount === 1 ? ' is' : ' are')) + ' hidden in the loaded range.';
    }
    if (typeof fitHeight === 'function') fitHeight();
  }
  // Existing filter querystring (without the leading "?") so the global page can
  // re-apply the same SchedulerFilter. Ignored by the scoped endpoints.
  var filterParams = window.location.search.replace(/^\?/, '');

  // ---- /api/v1/ feeds -------------------------------------------------
  // The scheduler reads its rows, slots, extent, history and polled changes
  // from /api/v1/ (the same data any API client gets). These adapters turn
  // the REST shapes into the event / row shapes the rest of this file uses.
  var V1 = CFG.v1;   // the /api/v1/ feeds (required)

  function v1Url(base, extra) {
    var parts = [];
    if (V1.scope) parts.push(V1.scope);
    if (extra) parts.push(extra);
    if (filterParams) parts.push(filterParams);
    return base + (base.indexOf('?') >= 0 ? '&' : '?') + parts.join('&');
  }

  function v1Window(start, end) {
    // Schedule windows are whole days (YYYY-MM-DD, inclusive).
    return 'start=' + start.toISOString().slice(0, 10) +
      '&end=' + end.toISOString().slice(0, 10);
  }

  function v1Slot(t) {
    var d = t.display || {};
    return {
      id: t.id, title: d.title, resourceId: t.user, userId: t.user,
      start: t.start, end: t.end, slot_type_name: t.slot_type_name,
      backgroundColor: d.colour, textColor: d.text_colour, icon: d.icon,
      can_edit: d.can_edit, is_comment: false, is_tentative: d.tentative,
      locked_reason: d.locked_reason, pending_reason: d.pending_reason,
      rm_managed: d.rm_managed,
      edit_url: d.edit_url, viewURL: d.view_url, out_of_scope: !!t.out_of_scope
    };
  }

  function v1Comment(c) {
    var d = c.display || {};
    return {
      id: c.id, title: d.title, resourceId: c.user, userId: c.user,
      start: c.start, end: c.end, color: d.colour, textColor: d.text_colour,
      icon: d.icon, can_edit: d.can_edit, edit_url: d.edit_url, is_comment: true
    };
  }

  function v1Events(payload) {
    var events = (payload.timeslots || []).map(v1Slot)
      .concat((payload.comments || []).map(v1Comment));
    // Holidays: a user's country's, plus global (country-less) ones.
    (payload.users || []).forEach(function (u) {
      (payload.holidays || []).forEach(function (h) {
        if (!h.country || h.country === u.country) {
          events.push({ id: h.id, title: h.reason, start: h.date, end: h.date,
                        allDay: true, display: 'background', resourceId: u.user });
        }
      });
    });
    if (V1.shadeAvailable) {
      (payload.availability || []).forEach(function (a) {
        (a.runs || []).forEach(function (r) {
          events.push({ id: 'avail-' + a.user + '-' + r.start, title: '',
                        start: r.start, end: dayAfter(r.end), display: 'background',
                        backgroundColor: V1.availableColour, resourceId: a.user });
        });
      });
    }
    return events;
  }

  function v1Row(r) {
    return {
      id: r.id, title: r.display, first_name: r.first_name, last_name: r.last_name,
      job_level: r.job_level_label, org_unit: r.org_unit, roles: r.roles,
      util: r.utilisation, url: r.web_url, businessHours: r.business_hours
    };
  }

  function v1Action(a) {
    return $.extend({}, a, { actor: a.actor ? a.actor.display : 'System' });
  }

  function v1Delta(d) {
    return {
      action_id: d.action_id,
      upserts: (d.timeslots || []).map(v1Slot).concat((d.comments || []).map(v1Comment)),
      removals: (d.removed_timeslots || []).map(function (id) { return { is_comment: false, id: id }; })
        .concat((d.removed_comments || []).map(function (id) { return { is_comment: true, id: id }; }))
    };
  }

  // A schedule window is capped at 366 days, so a long view (e.g. after Fit)
  // is fetched as consecutive chunks and merged.
  var V1_MAX_DAYS = 360;
  function v1Schedule(start, end) {
    var chunks = [], cur = new Date(start);
    while (cur < end) {
      var next = new Date(Math.min(end.getTime(), cur.getTime() + V1_MAX_DAYS * 86400000));
      chunks.push([new Date(cur), next]);
      cur = new Date(next.getTime() + 86400000);
    }
    var requests = chunks.map(function (c) {
      return $.ajax({ url: v1Url(V1.schedule, v1Window(c[0], c[1])), method: 'GET' });
    });
    return $.when.apply($, requests).then(function () {
      var results = requests.length === 1 ? [arguments[0]]
        : Array.prototype.map.call(arguments, function (a) { return a[0]; });
      var merged = { timeslots: [], comments: [], holidays: [], availability: [], users: [] };
      var seen = { timeslots: {}, comments: {}, holidays: {} };
      results.forEach(function (r) {
        ['timeslots', 'comments', 'holidays'].forEach(function (k) {
          (r[k] || []).forEach(function (x) {
            if (!seen[k][x.id]) { seen[k][x.id] = true; merged[k].push(x); }
          });
        });
        merged.availability = merged.availability.concat(r.availability || []);
        if (!merged.users.length) merged.users = r.users || [];
      });
      return v1Events(merged);
    });
  }

  function buildUrl(base, start, end) {
    var q = 'start=' + encodeURIComponent(start) + '&end=' + encodeURIComponent(end);
    if (filterParams) q += '&' + filterParams;
    return base + '?' + q;
  }

  var csrf = $('input[name="csrfmiddlewaretoken"]').val();

  var container = document.getElementById('vis-timeline');
  var groups = new vis.DataSet();
  var items = new vis.DataSet();

  // Axis label formats. We drive the axis scale ourselves (see chooseAxisScale) so
  // it cleanly steps day -> week -> month -> year, never vis's "every 2-3 days".
  var MAJOR = {
    hour: 'ddd D MMMM', weekday: 'MMMM YYYY', day: 'MMMM YYYY',
    week: 'MMMM YYYY', month: 'YYYY', year: ''
  };
  var MINOR_STR = {
    hour: 'HH:mm', weekday: 'ddd D', day: 'D',
    week: 'D MMM', month: 'MMM', year: 'YYYY'
  };
  // Weekday initials for the tight day tiers. moment has no single-letter token,
  // so these render via a whole-minorLabels function (vis rejects a function on an
  // individual key — it only accepts a format string there, or a function for the
  // entire minorLabels object).
  var DOW_ONE = ['S', 'M', 'T', 'W', 'T', 'F', 'S'];
  var DOW_TWO = ['Su', 'Mo', 'Tu', 'We', 'Th', 'Fr', 'Sa'];
  var DOW_THREE = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
  // Two-line label: weekday stacked over the date number ("Mon" / "1"). vis renders
  // axis labels as HTML (xss protection is disabled), so <br> gives the break. The
  // weekday width adapts to zoom (3 → 2 → 1 char); the second line is always the date.
  function dayLabel(dow, date) { return '<span class="sched-day2">' + dow + '<br>' + new Date(date).getDate() + '</span>'; }
  function fmtDayThree(date) { return dayLabel(DOW_THREE[new Date(date).getDay()], date); }
  function fmtDayTwo(date) { return dayLabel(DOW_TWO[new Date(date).getDay()], date); }
  function fmtDayOne(date) { return dayLabel(DOW_ONE[new Date(date).getDay()], date); }
  // dayFmt is either a moment format string (object form) OR a function(date) for the
  // 'day' scale (whole-minorLabels function form; other scales fall back to moment).
  function buildFormat(dayFmt) {
    if (typeof dayFmt === 'function') {
      return {
        minorLabels: function (date, scale, step) {
          if (scale === 'day') return dayFmt(date);
          return (typeof moment !== 'undefined')
            ? moment(date).format(MINOR_STR[scale] || 'D')
            : String(new Date(date).getDate());
        },
        majorLabels: MAJOR
      };
    }
    var minor = {
      hour: MINOR_STR.hour, weekday: MINOR_STR.weekday, day: dayFmt || 'D',
      week: MINOR_STR.week, month: MINOR_STR.month, year: MINOR_STR.year
    };
    return { minorLabels: minor, majorLabels: MAJOR };
  }

  var options = {
    stack: true,
    // No horizontal item margin: day-blocks render edge-to-edge, so a 3px gap
    // requirement would make back-to-back bookings (touching at the day boundary)
    // count as overlapping and stack into a needless staircase. Vertical margin
    // still spaces genuinely-overlapping slots when they do stack.
    margin: { item: { horizontal: 0, vertical: 3 }, axis: 6 },
    zoomMin: 1000 * 60 * 60 * 24 * 2,           // ~2 days
    zoomMax: 1000 * 60 * 60 * 24 * 365 * 4,     // ~4 years
    verticalScroll: true,
    horizontalScroll: false,
    zoomKey: 'ctrlKey',
    zoomFriction: 8,
    moveable: true,
    zoomable: true,
    selectable: true,
    multiselect: false,
    groupHeightMode: 'auto',
    // 'auto': labels stick to the visible edge. A bar wider than the window (e.g. a
    // multi-month booking) would otherwise anchor its label to its own off-screen left
    // edge and show no text; 'auto' slides the label to the panel edge so it stays
    // readable, while narrow/fully-visible slots still read from their left as before.
    align: 'auto',
    tooltip: { followMouse: true, overflowMethod: 'cap' },
    xss: { disabled: true },
    editable: readonly ? false : { updateTime: true, updateGroup: true, add: false, remove: false, overrideItems: false },
    onMove: onItemMove,
    groupOrder: function (a, b) { return (a.order || 0) - (b.order || 0); },
    orientation: 'top',
    format: buildFormat('D')
  };

  var timeline = new vis.Timeline(container, items, groups, options);

  // Initial window: ~1 week back, ~5 weeks forward — days are legible by default.
  var now = new Date();
  var winStart = new Date(now.getTime() - 7 * 24 * 60 * 60 * 1000);
  var winEnd = new Date(now.getTime() + 35 * 24 * 60 * 60 * 1000);
  timeline.setWindow(winStart, winEnd, { animation: false });

  // Size the timeline to the space above the fixed footer; it then provides
  // its own internal vertical scrollbar for the long resource list.
  var footerEl = document.querySelector('footer');
  function storedInt(key, lo, hi) {
    var v = parseInt(localStorage.getItem(key), 10);
    return isNaN(v) ? null : Math.max(lo, Math.min(hi, v));
  }
  var EMBED_MIN = 240, EMBED_MAX = 1600;
  var embedHeight = embedded ? storedInt('sched-embed-h', EMBED_MIN, EMBED_MAX) : null;
  function fitHeight() {
    var cTop = container.getBoundingClientRect().top;
    // The global scheduler has a fixed-bottom footer, so clamp to it. Scoped
    // pages (job/phase, incl. the read-only detail tab) scroll normally with the
    // footer below the fold — size to the viewport, or the timeline collapses to
    // a short strip and "doesn't show as far".
    var bottom = (CFG.scope === 'global' && footerEl)
      ? footerEl.getBoundingClientRect().top
      : window.innerHeight;
    var h = Math.max(240, Math.floor(bottom - cTop - 8));
    // Bounded preview inside a detail tab; its bottom handle overrides the cap.
    if (embedded) h = embedHeight || Math.min(h, 520);
    container.style.height = h + 'px';
    timeline.setOptions({ minHeight: h, maxHeight: h });
  }
  fitHeight();
  window.addEventListener('load', fitHeight);
  if (footerEl && window.ResizeObserver) {
    new ResizeObserver(function () { fitHeight(); }).observe(footerEl);
  }

  // Drive the time-axis scale from pixels-per-day so we never land on vis's
  // awkward "every 2-3 days" step: day(number) -> day(weekday+number) -> week -> month -> year.
  var currentAxisKey = null;
  function chooseAxisScale() {
    var centerEl = container.querySelector('.vis-panel.vis-center');
    var widthPx = centerEl ? centerEl.clientWidth : 0;
    if (!widthPx) return;
    var w = timeline.getWindow();
    var ppd = 86400000 / ((w.end - w.start) / widthPx);   // pixels per day
    var scale, dayFmt = null, dayKey = '';
    if (ppd >= 55) { scale = 'day'; dayFmt = fmtDayThree; dayKey = 'd3'; }        // roomy: "Mon" / "1"
    else if (ppd >= 28) { scale = 'day'; dayFmt = fmtDayTwo; dayKey = 'd2'; }     // "Mo" / "1"
    else if (ppd >= 16) { scale = 'day'; dayFmt = fmtDayOne; dayKey = 'd1'; }     // "M" / "1"
    else if (ppd >= 3.5) { scale = 'week'; }
    else if (ppd >= 0.6) { scale = 'month'; }
    else { scale = 'year'; }
    var key = scale + '|' + dayKey;
    if (key === currentAxisKey) return;
    currentAxisKey = key;
    // At coarse zoom (week and wider) drop the item labels. vis forces every range
    // item to be at least as wide as its content, so labelled short (e.g. 1-day)
    // slots get force-widened to their text width, overlap their neighbours and
    // (stack: true) pile into tall towers that scroll out of view — the "slots
    // disappear when zoomed out" glitch. Hiding the label collapses that minimum so
    // bars keep their true time-width and stacking reflects only real overlaps.
    // Toggle BEFORE setOptions so the redraw re-measures with labels hidden.
    container.classList.toggle('sched-coarse', scale !== 'day');
    timeline.setOptions({ timeAxis: { scale: scale, step: 1 }, format: buildFormat(dayFmt) });
  }
  chooseAxisScale();

  var resizeTimer = null;
  window.addEventListener('resize', function () {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(function () { fitHeight(); chooseAxisScale(); forceRanged(); }, 150);
  });

  // ---- Resizable panels (T-13): name column, side panel, embedded height ----
  // Plain pointer events; sizes persist per browser in localStorage.
  function dragHandle(handle, axis, onMove, onEnd) {
    handle.addEventListener('pointerdown', function (e) {
      if (e.button !== 0 || e.target.closest('button')) return;
      e.preventDefault();
      handle.setPointerCapture(e.pointerId);
      handle.classList.add('is-dragging');
      document.body.classList.add('sched-resizing', axis);
      var move = function (ev) { onMove(ev); };
      var up = function () {
        handle.removeEventListener('pointermove', move);
        handle.removeEventListener('pointerup', up);
        handle.removeEventListener('pointercancel', up);
        handle.classList.remove('is-dragging');
        document.body.classList.remove('sched-resizing', axis);
        if (onEnd) onEnd();
      };
      handle.addEventListener('pointermove', move);
      handle.addEventListener('pointerup', up);
      handle.addEventListener('pointercancel', up);
    });
  }

  var reflowFrame = null;
  function reflow() {
    if (reflowFrame) return;
    reflowFrame = requestAnimationFrame(function () {
      reflowFrame = null;
      fitHeight(); chooseAxisScale(); timeline.redraw();
      placeLabelHandle();
    });
  }

  // Name column: drag the handle on the label column's right edge.
  var LABEL_MIN = 140, LABEL_MAX = 480;
  var labelWidth = storedInt('sched-label-w', LABEL_MIN, LABEL_MAX) || 250;
  container.style.setProperty('--sched-label-w', labelWidth + 'px');
  var labelHandle = document.createElement('div');
  labelHandle.className = 'sched-label-resizer';
  labelHandle.title = 'Drag to resize the name column';
  labelHandle.setAttribute('role', 'separator');
  container.appendChild(labelHandle);
  function placeLabelHandle() {
    var left = container.querySelector('.vis-panel.vis-left');
    labelHandle.style.left = (left ? left.offsetWidth : labelWidth) + 'px';
  }
  dragHandle(labelHandle, 'col', function (ev) {
    var x = ev.clientX - container.getBoundingClientRect().left;
    labelWidth = Math.max(LABEL_MIN, Math.min(LABEL_MAX, Math.round(x)));
    container.style.setProperty('--sched-label-w', labelWidth + 'px');
    reflow();
  }, function () {
    localStorage.setItem('sched-label-w', String(labelWidth));
  });
  timeline.on('changed', placeLabelHandle);
  placeLabelHandle();

  // Side panel on job / phase schedule pages: splitter + collapse button.
  var split = document.getElementById('sched-split');
  var splitHandle = document.getElementById('sched-split-handle');
  if (split && splitHandle) {
    var PANEL_MIN = 220, PANEL_MAX_FRAC = 0.6;
    var panelWidth = storedInt('sched-panel-w', PANEL_MIN, 2000);
    var applyPanel = function () {
      if (panelWidth) split.style.setProperty('--sched-panel-w', panelWidth + 'px');
    };
    var setCollapsed = function (collapsed) {
      split.classList.toggle('is-collapsed', collapsed);
      var icon = splitHandle.querySelector('.sched-split-toggle .fas');
      if (icon) {
        icon.classList.toggle('fa-chevron-right', !collapsed);
        icon.classList.toggle('fa-chevron-left', collapsed);
      }
      localStorage.setItem('sched-panel-collapsed', collapsed ? '1' : '0');
      reflow();
    };
    applyPanel();
    setCollapsed(localStorage.getItem('sched-panel-collapsed') === '1');
    dragHandle(splitHandle, 'col', function (ev) {
      if (split.classList.contains('is-collapsed')) return;
      var rect = split.getBoundingClientRect();
      var w = Math.round(rect.right - ev.clientX);
      panelWidth = Math.max(PANEL_MIN, Math.min(Math.round(rect.width * PANEL_MAX_FRAC), w));
      applyPanel();
      reflow();
    }, function () {
      if (panelWidth) localStorage.setItem('sched-panel-w', String(panelWidth));
    });
    var toggle = document.getElementById('sched-split-toggle');
    if (toggle) {
      toggle.addEventListener('click', function () {
        setCollapsed(!split.classList.contains('is-collapsed'));
      });
    }
  }

  // Embedded timelines (detail tabs): a bottom handle sets the height.
  if (embedded) {
    var embedHandle = document.createElement('div');
    embedHandle.className = 'sched-embed-resizer';
    embedHandle.title = 'Drag to resize the timeline';
    embedHandle.setAttribute('role', 'separator');
    embedHandle.setAttribute('aria-orientation', 'horizontal');
    container.insertAdjacentElement('afterend', embedHandle);
    dragHandle(embedHandle, 'row', function (ev) {
      var top = container.getBoundingClientRect().top;
      embedHeight = Math.max(EMBED_MIN, Math.min(EMBED_MAX, Math.round(ev.clientY - top)));
      reflow();
    }, function () {
      if (embedHeight) localStorage.setItem('sched-embed-h', String(embedHeight));
    });
  }

  // Any container width change (splitter drag, collapse, tab shown) re-flows.
  if (window.ResizeObserver) {
    var lastWidth = container.clientWidth;
    new ResizeObserver(function () {
      if (container.clientWidth === lastWidth) return;   // height changes are ours
      lastWidth = container.clientWidth;
      reflow();
    }).observe(container);
  }

  // ---- Loading helpers (subtle, non-blocking: toolbar spinner + top progress bar) ----
  var inflight = 0;
  var loadingEl = document.getElementById('sched-loading');
  var progressEl = document.getElementById('sched-progress');
  function loading(on) {
    inflight = Math.max(0, inflight + (on ? 1 : -1));
    var active = inflight > 0;
    if (loadingEl) loadingEl.classList.toggle('is-active', active);
    if (progressEl) progressEl.classList.toggle('is-active', active);
  }

  // Friendly message for a failed modal/action request, keyed on HTTP status.
  // The server may still return JSON/HTML with detail; fall back to a sensible
  // default per status so the user is never left staring at a modal that never
  // opened (e.g. a 403 permission denial when booking a phase slot).
  function ajaxErrorMessage(jqXHR) {
    var status = jqXHR ? jqXHR.status : 0;
    // Prefer a server-supplied message if the body is JSON with .error/.message.
    var resp = jqXHR && jqXHR.responseJSON;
    if (resp && (resp.error || resp.message)) return resp.error || resp.message;
    if (status === 403) {
      return "You don't have permission to do that. If you think this is a " +
             'mistake, contact the job/unit owner.';
    }
    if (status === 401) return 'Your session has expired — please refresh and sign in again.';
    if (status === 404) return 'That item could no longer be found. It may have been removed.';
    if (status === 0)   return 'Could not reach the server. Check your connection and try again.';
    if (status >= 500)  return 'Something went wrong on the server. Please try again shortly.';
    return 'Something went wrong. Please try again.';
  }

  function ajaxErrorTitle(jqXHR) {
    var status = jqXHR ? jqXHR.status : 0;
    if (status === 401) return 'Session expired';
    if (status === 403) return 'Not allowed';
    if (status === 404) return 'Not found';
    return 'Error';
  }

  function notifyAjaxError(jqXHR) {
    var status = jqXHR ? jqXHR.status : 0;
    // Expired session: the AjaxLoginRedirect401 middleware turns login_required's
    // 302->login into a 401 for XHRs. The site-wide sign-in prompt
    // (templates/js/session.js) handles it; reload only if that isn't loaded.
    if (status === 401) {
      if (window.Chaotica && Chaotica.checkSession) return;
      if (typeof Swal !== 'undefined') {
        Swal.fire(ajaxErrorTitle(jqXHR), ajaxErrorMessage(jqXHR), 'warning')
          .then(function () { window.location.reload(); });
      } else {
        alert(ajaxErrorMessage(jqXHR));
        window.location.reload();
      }
      return;
    }
    var icon = (status === 403 || status === 404) ? 'warning' : 'error';
    if (typeof Swal !== 'undefined') {
      Swal.fire(ajaxErrorTitle(jqXHR), ajaxErrorMessage(jqXHR), icon);
    } else {
      alert(ajaxErrorMessage(jqXHR));
    }
  }

  // Shared loader for the create/edit modal partials. Fetches the form HTML and,
  // on success, injects it into #mainModal and shows it. On any HTTP error it
  // surfaces a friendly message instead of silently doing nothing. Returns the
  // jqXHR so callers can chain if needed.
  function loadModalForm(url, method) {
    loading(true);
    return $.ajax({ url: url, type: method || 'get', dataType: 'json' })
      .done(function (data) {
        if (data && data.html_form) {
          $('#mainModalContent').html(data.html_form);
          $('#mainModal').modal('show');
        } else {
          notifyAjaxError({ status: 0, responseJSON: data });
        }
      })
      .fail(function (jqXHR) { notifyAjaxError(jqXHR); })
      .always(function () { loading(false); });
  }

  function utilBadgeClass(util) {
    if (util >= 90) return 'badge-phoenix-danger';
    if (util >= 70) return 'badge-phoenix-success';
    if (util >= 40) return 'badge-phoenix-warning';
    return 'badge-phoenix-secondary';
  }

  function escapeHtml(s) {
    return (s == null ? '' : String(s)).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function buildGroupContent(r) {
    var name = escapeHtml(r.title || ((r.first_name || '') + ' ' + (r.last_name || '')).trim());
    var lvl = escapeHtml(r.job_level || '');
    var org = escapeHtml(r.org_unit || '');
    var util = Math.round((r.util != null) ? r.util : 0);
    var roles = (r.roles || []).map(function (role) {
      return '<span class="sched-role">' + escapeHtml(role) + '</span>';
    }).join('');
    var nameHtml = r.url
      ? '<a class="name" href="' + escapeHtml(r.url) + '">' + name + '</a>'
      : '<span class="name">' + name + '</span>';
    // Level and org unit share a line ("CL8 - Associate Manager · Prague").
    var subParts = [];
    if (lvl) subParts.push(lvl);
    if (org) subParts.push('<span class="sched-org">' + org + '</span>');
    return '<div class="sched-res">' +
             '<span class="meta">' +
               nameHtml +
               (subParts.length ? '<span class="lvl">' + subParts.join(' · ') + '</span>' : '') +
               (roles ? '<span class="sched-roles">' + roles + '</span>' : '') +
             '</span>' +
             '<span class="badge badge-phoenix ' + utilBadgeClass(util) + '">' + util + '%</span>' +
           '</div>';
  }

  // ---- Members (resources -> groups) ----
  function loadMembers() {
    loading(true);
    var w = timeline.getWindow();
    $.ajax({
      url: v1Url(V1.resources, v1Window(w.start, w.end)),
      method: 'GET',
      success: function (data) {
        data = (data.users || []).map(v1Row);
        var g = data.map(function (r, idx) {
          return {
            id: r.id, content: buildGroupContent(r), order: idx, util: r.util,
            workingHours: r.workingHours || r.businessHours || null
          };
        });
        groups.update(g);
      },
      complete: function () { loading(false); }
    });
  }

  // ---- Slots / comments / holidays (events -> items) ----
  function dayAfter(d) {
    var x = new Date(d);
    x.setDate(x.getDate() + 1);
    return x;
  }
  function startOfDay(d) { var x = new Date(d); x.setHours(0, 0, 0, 0); return x; }
  function startOfNextDay(d) { var x = startOfDay(d); x.setDate(x.getDate() + 1); return x; }
  // Turn a #rgb/#rrggbb into an rgba() so a configured background colour can be
  // used as a subtle shade behind slots. Non-hex input is passed through as-is.
  function hexToRgba(hex, alpha) {
    if (!hex) return null;
    var h = String(hex).trim().replace(/^#/, '');
    if (h.length === 3) h = h[0] + h[0] + h[1] + h[1] + h[2] + h[2];
    if (h.length !== 6 || /[^0-9a-fA-F]/.test(h)) return hex;
    return 'rgba(' + parseInt(h.slice(0, 2), 16) + ',' + parseInt(h.slice(2, 4), 16) +
      ',' + parseInt(h.slice(4, 6), 16) + ',' + alpha + ')';
  }

  function buildTooltip(e) {
    var t = e.title || '';
    var type = e.slot_type_name || '';
    // Don't duplicate the slot type when the title already conveys it — e.g.
    // delivery slots end with the "Delivery" role, internal slots == the type.
    if (type && t.toLowerCase().indexOf(type.toLowerCase()) === -1) {
      t = type + ': ' + t;
    }
    return t;
  }

  function mapEvent(e) {
    var isBackground = (e.display === 'background') || e.allDay === true;
    if (isBackground) {
      var endBg = e.end;
      if (!endBg || new Date(endBg) <= new Date(e.start)) endBg = dayAfter(e.start);
      var isHoliday = e.allDay === true;
      // Holidays keep their red tint; a server-provided colour (e.g. the green
      // "available" shading) is applied as a subtle rgba; otherwise the default
      // grey (out-of-scope) tint.
      var bgFill;
      if (isHoliday) {
        bgFill = 'rgba(220,53,69,0.12)';
      } else if (e.backgroundColor) {
        bgFill = hexToRgba(e.backgroundColor, 0.18);
      } else {
        bgFill = 'rgba(120,130,150,0.10)';
      }
      return {
        id: 'bg-' + e.id + '-' + e.resourceId,
        group: e.resourceId,
        start: e.start,
        end: endBg,
        type: 'background',
        content: escapeHtml(e.title || ''),
        style: 'background-color:' + bgFill + ';'
      };
    }
    var bg = e.backgroundColor || e.color || '#5e6e82';
    var fg = e.textColor || 'white';
    var idPrefix = e.is_comment ? 'cmt-' : 'slot-';
    var icon = e.icon ? '<i class="' + e.icon + ' me-1"></i>' : '';
    // Work is booked by the day (9-5 etc.), so render each booking as a full-day
    // block edge-to-edge — no intra-day gaps. Real times are re-derived from the
    // resource's working hours on drag/resize (see onItemMove). Comments keep
    // their exact time.
    var dispStart = e.start, dispEnd = e.end;
    if (!e.is_comment) {
      dispStart = startOfDay(e.start);
      dispEnd = startOfNextDay(e.end);
    }
    // On a job/phase-scoped view, a member's other commitments are shown FADED
    // (never hidden) so gaps can be trusted; they aren't editable from here.
    var faded = !!e.out_of_scope;
    var canEdit = !!e.can_edit && !faded;
    // Booking guard: the server marks slots on finished phases (or inactive
    // jobs) as locked — show a lock and say why in the tooltip. Slots on a
    // Draft phase are only *waiting* for scope sign-off: still editable, so
    // they get an hourglass rather than a padlock.
    var locked = !!e.locked_reason;
    var pending = !locked && !!e.pending_reason;
    if (locked) icon = '<i class="fa-solid fa-lock me-1"></i>' + icon;
    else if (pending) icon = '<i class="fa-solid fa-hourglass-half me-1"></i>' + icon;
    // Resource Manager owns it (PULL sync): badge it so it's clearly not
    // editable here.
    if (e.rm_managed) icon = '<span class="sched-rm-badge me-1" title="Managed in RM">RM</span>' + icon;
    return {
      id: idPrefix + e.id,
      group: e.resourceId,
      start: dispStart,
      end: dispEnd,
      content: icon + escapeHtml(e.title || ''),
      title: escapeHtml(buildTooltip(e) + (locked ? '\nLocked: ' + e.locked_reason : '') + (pending ? '\n' + e.pending_reason : '')),
      className: (e.is_comment ? 'cmt' : '') + (faded ? ' sched-faded' : '') + (e.is_tentative ? ' sched-slot-tentative' : '') + (locked ? ' sched-slot-locked' : '') + (pending ? ' sched-slot-pending' : ''),
      style: 'background-color:' + bg + '; color:' + fg + '; border-color:' + bg + ';',
      editable: canEdit ? { updateTime: true, updateGroup: true, remove: false } : false,
      _meta: {
        origId: e.id,
        isComment: !!e.is_comment,
        canEdit: canEdit,
        editUrl: canEdit ? e.edit_url : null,
        userId: e.userId,
        // Read-only items open an info popup instead (see showItemInfo).
        info: {
          title: e.title || '',
          type: e.slot_type_name || '',
          start: e.start,
          end: e.end,
          lockedReason: e.locked_reason || null,
          rmManaged: !!e.rm_managed,
          outOfScope: faded,
          viewUrl: e.viewURL || null
        }
      }
    };
  }

  // ---- Track which time ranges have actually been fetched ----
  var loadedRanges = [];
  var unloadedIds = [];

  function addLoadedRange(s, e) {
    loadedRanges.push([s, e]);
    loadedRanges.sort(function (a, b) { return a[0] - b[0]; });
    var merged = [];
    for (var i = 0; i < loadedRanges.length; i++) {
      var r = loadedRanges[i];
      if (merged.length && r[0] <= merged[merged.length - 1][1]) {
        merged[merged.length - 1][1] = Math.max(merged[merged.length - 1][1], r[1]);
      } else { merged.push([r[0], r[1]]); }
    }
    loadedRanges = merged;
  }

  function resetLoadedRanges() {
    loadedRanges = [];
    if (unloadedIds.length) { items.remove(unloadedIds); unloadedIds = []; }
  }

  function renderUnloaded() {
    if (unloadedIds.length) { items.remove(unloadedIds); unloadedIds = []; }
    var w = timeline.getWindow();
    var ws = w.start.getTime(), we = w.end.getTime();
    var cursor = ws, gaps = [];
    for (var i = 0; i < loadedRanges.length; i++) {
      var r = loadedRanges[i];
      if (r[1] <= ws || r[0] >= we) continue;
      if (r[0] > cursor) gaps.push([cursor, Math.min(r[0], we)]);
      cursor = Math.max(cursor, r[1]);
      if (cursor >= we) break;
    }
    if (cursor < we) gaps.push([cursor, we]);
    gaps.forEach(function (g, idx) {
      var id = 'unloaded-' + idx;
      unloadedIds.push(id);
      items.add({ id: id, start: new Date(g[0]), end: new Date(g[1]),
                  type: 'background', className: 'sched-unloaded' });
    });
  }

  function pruneFar() {
    var w = timeline.getWindow();
    var span = w.end - w.start;
    var lo = w.start.getTime() - span * 2;
    var hi = w.end.getTime() + span * 2;
    var rm = [];
    items.get().forEach(function (it) {
      var id = String(it.id);
      if (id.indexOf('__sel__') === 0 || id.indexOf('unloaded-') === 0) return;
      var st = new Date(it.start).getTime();
      var en = it.end ? new Date(it.end).getTime() : st;
      if (en < lo || st > hi) rm.push(it.id);
    });
    if (rm.length) items.remove(rm);
  }

  function loadSlots() {
    loading(true);
    var w = timeline.getWindow();
    var span = w.end - w.start;
    var s = new Date(w.start.getTime() - span);
    var en = new Date(w.end.getTime() + span);
    var request = v1Schedule(s, en);
    request.then(function (data) {
        // Optionally drop out-of-scope ("other") slots so the view isn't noisy.
        var rows = showOthers ? data : data.filter(function (e) { return !e.out_of_scope; });
        paintHiddenBanner(data.length - rows.length);
        var mapped = rows.map(mapEvent);
        var keep = {};
        mapped.forEach(function (m) { keep[m.id] = true; });
        var stale = items.getIds().filter(function (id) {
          id = String(id);
          if (id.indexOf('__sel__') === 0 || id.indexOf('unloaded-') === 0) return false;
          return !keep[id];
        });
        if (stale.length) items.remove(stale);
        items.update(mapped);
        loadedRanges = [];
        addLoadedRange(s.getTime(), en.getTime());
        renderUnloaded();
    }).always(function () { loading(false); });
  }

  // ---- Drag / resize / move-to-another-user ----
  function onItemMove(item, callback) {
    var meta = item._meta || {};
    if (!meta.canEdit) { callback(null); return; }
    Swal.fire({
      title: 'Save the change?',
      showCancelButton: true,
      confirmButtonText: 'Save'
    }).then(function (result) {
      if (!result.isConfirmed) { callback(null); return; }
      var changeBase = meta.isComment ? CFG.changeCommentDateUrl : CFG.changeDateUrl;
      // Blocks render as whole days; re-derive real working-hours times from the
      // destination resource so stored times stay clean 9-5 (not midnight).
      var startISO, endISO;
      if (meta.isComment) {
        startISO = new Date(item.start).toISOString();
        endISO = new Date(item.end).toISOString();
      } else {
        var lastDay = new Date(new Date(item.end).getTime() - 1);  // step back into the final day
        var wr = snapRange(item.group, item.start, lastDay);
        startISO = wr.start;
        endISO = wr.end;
      }
      saveItemMove(item, callback, changeBase, meta, startISO, endISO, false);
    });
  }

  function saveItemMove(item, callback, changeBase, meta, startISO, endISO, force, reason) {
    loading(true);
    var payload = {
      pk: meta.origId,
      start: startISO,
      end: endISO,
      user: item.group,           // moving rows reassigns the user
      csrfmiddlewaretoken: csrf
    };
    if (force) { payload.force = 1; }
    if (reason) { payload.override_reason = reason; }
    $.ajax({
      url: changeBase + meta.origId,
      type: 'POST',
      dataType: 'json',
      data: payload,
      success: function (resp) {
        // Standard rejection / warning / confirmation decode (see schedulerResponse).
        window.schedulerResponse(resp, {
          onSuccess: function () { callback(item); loadSlots(); loadMembers(); refreshCards(); },
          resubmit: function (f, reason) { saveItemMove(item, callback, changeBase, meta, startISO, endISO, true, reason); },
          onReject: function () { callback(null); }  // revert the dragged item
        });
      },
      error: function () {
        Swal.fire('Error', 'Something went wrong saving the change.', 'error');
        callback(null);
      },
      complete: function () { loading(false); }
    });
  }

  // ---- Double-click an item to open the edit modal (reuses #mainModal) ----
  timeline.on('doubleClick', function (props) {
    if (props.item == null) return;
    var it = items.get(props.item);
    var meta = it && it._meta;
    if (!meta) return;
    if (!readonly && meta.editUrl) { loadModalForm(meta.editUrl); return; }
    showItemInfo(meta);
  });

  // ---- Single-click a read-only item (locked, RM-managed, leave, out of
  // scope) to see what it is and why it can't be changed. Editable items keep
  // single-click for selecting/dragging. ----
  timeline.on('click', function (props) {
    if (props.item == null || props.what !== 'item') return;
    var it = items.get(props.item);
    var meta = it && it._meta;
    if (!meta || (!readonly && meta.editUrl)) return;
    showItemInfo(meta);
  });

  function showItemInfo(meta) {
    var info = meta.info;
    if (!info || Swal.isVisible()) return;
    var fmt = 'ddd D MMM YYYY';
    var s = moment(info.start), e = moment(info.end);
    var when = s.isSame(e, 'day') ? s.format(fmt) : s.format(fmt) + ' – ' + e.format(fmt);
    var html = '<div class="text-start fs-9">';
    if (info.type && info.type !== info.title) html += '<div class="text-body-tertiary mb-1">' + escapeHtml(info.type) + '</div>';
    html += '<div class="mb-2"><i class="fa-regular fa-calendar me-2"></i>' + escapeHtml(when) + '</div>';
    var reason = info.lockedReason;
    if (!reason && info.outOfScope) reason = 'This booking is outside the job/phase you are viewing, so it can only be changed from the main schedule.';
    if (!reason && !meta.isComment && !info.viewUrl) reason = "You can't edit this booking here.";
    if (reason) {
      html += '<div class="alert alert-subtle-warning d-flex align-items-start py-2 mb-2" role="alert">' +
        '<i class="fa-solid fa-lock me-2 mt-1"></i><div>' + escapeHtml(reason) + '</div></div>';
    }
    html += '</div>';
    Swal.fire({
      title: escapeHtml(info.title),
      html: html,
      customClass: { title: 'fs-6' },
      showCancelButton: !!info.viewUrl,
      confirmButtonText: info.viewUrl ? 'Open phase' : 'Close',
      cancelButtonText: 'Close'
    }).then(function (res) {
      if (res.isConfirmed && info.viewUrl) window.location.href = info.viewUrl;
    });
  }

  // The reused create/edit modal partials carry their own inline submit handlers
  // which implement the logic-check + `force` bypass flow. They expect these globals
  // (which normally live in the FullCalendar scheduler). Provide them so the modals
  // work unchanged. We deliberately do NOT add our own #mainModal submit handler.
  window.calendar = { refetchEvents: loadSlots, refetchResources: loadMembers };

  // ---------------------------------------------------------------------------
  // Standard scheduler-response handler.
  // Every scheduler mutation endpoint returns one of three outcomes; decode them
  // the same way everywhere (drag/resize + all slot modals) instead of hand-rolling
  // it per call site:
  //   • CONFIRMATION — data.form_is_valid === true            → opts.onSuccess(data)
  //   • WARNING      — logic check failed but bypassable       → ask; "Save anyway"
  //                                                              runs opts.resubmit(true),
  //                                                              cancel runs opts.onReject()
  //   • REJECTION    — logic check failed & non-bypassable, OR a plain form/validation
  //                    error                                    → show the reason;
  //                                                              opts.onFormError(data)
  //                                                              handles field errors,
  //                                                              else a Swal + opts.onReject()
  //
  // opts (all optional except onSuccess):
  //   onSuccess(data)   confirmation.
  //   resubmit(force, reason)  called with true (+ the optional override reason)
  //                     to bypass a warning. Omit to make warnings
  //                     behave as plain rejections (no "Save anyway").
  //   onFormError(data) field/validation errors (e.g. re-render html_form). Default:
  //                     Swal the derived plain-text reason.
  //   onReject()        called after any rejection / cancelled warning (e.g. to revert
  //                     an optimistic UI change).
  window.schedulerRejectReason = function (data) {
    if (!data) { return 'The change was rejected. Check overlaps / constraints.'; }
    if (data.error) { return data.error; }
    if (data.form_errors) {
      var parts = [];
      Object.keys(data.form_errors).forEach(function (field) {
        var label = field === '__all__' ? '' : (field + ': ');
        [].concat(data.form_errors[field]).forEach(function (msg) {
          parts.push(label + (msg && msg.message ? msg.message : msg));
        });
      });
      if (parts.length) { return parts.join(' '); }
    }
    return 'The change was rejected. Check overlaps / constraints.';
  };

  window.schedulerResponse = function (data, opts) {
    opts = opts || {};
    var reject = function () { if (opts.onReject) { opts.onReject(); } };

    if (data && data.form_is_valid) {
      if (opts.onSuccess) { opts.onSuccess(data); }
      return;
    }

    if (data && data.logic_checks_failed) {
      if (data.logic_checks_can_bypass && typeof opts.resubmit === 'function') {
        Swal.fire({
          title: 'Warning',
          icon: 'warning',
          html: data.logic_checks_feedback,
          input: 'textarea',
          inputLabel: 'Reason (optional)',
          inputPlaceholder: 'Why is this OK? Recorded in the schedule history.',
          showCancelButton: true,
          confirmButtonText: 'Save anyway'
        }).then(function (r) {
          if (r.isConfirmed) { opts.resubmit(true, (r.value || '').trim()); }
          else { reject(); }
        });
      } else {
        Swal.fire({
          title: 'Could not save',
          icon: 'error',
          html: data.logic_checks_feedback || window.schedulerRejectReason(data)
        });
        reject();
      }
      return;
    }

    // Plain form/validation error (rejection).
    if (opts.onFormError) {
      opts.onFormError(data);
    } else {
      Swal.fire('Could not save', window.schedulerRejectReason(data), 'warning');
    }
    reject();
  };

  function reloadCard(url, sel) {
    if (!url) return;
    $.get(url, function (html) { $(sel).html(html); });
  }
  var cards = CFG.cards || null;
  window.refreshUtilisation   = function () { if (cards) reloadCard(cards.util, '#schedule-util-container'); };
  window.refreshUserBreakdown = function () { if (cards) reloadCard(cards.userBreakdown, '#schedule-user-breakdown-container'); };
  window.refreshPhaseStatus   = function () { if (cards) reloadCard(cards.phaseStatus, '#schedule-phase-status-container'); };
  function refreshCards() {
    window.refreshUtilisation();
    window.refreshUserBreakdown();
    window.refreshPhaseStatus();
  }

  // The slot modals are injected via AJAX after page load, so the select2 /
  // datepicker libraries' own auto-init never fires for them. Re-init on open.
  $('#mainModal').on('shown.bs.modal', function () {
    $('#mainModal .django-select2, #mainModal .select2-widget')
      .not('.select2-hidden-accessible').each(function () {
        var $el = $(this);
        var opts = { dropdownParent: $('#mainModal .modal-content'), width: '100%' };
        if ($.fn.djangoSelect2) { $el.djangoSelect2(opts); }
        else if ($.fn.select2) { $el.select2(opts); }
      });
    var content = document.querySelector('#mainModal .modal-content');
    if (content && content.querySelector('[data-dbdp-config][name]')) {
      content.dispatchEvent(new Event('DOMNodeInserted', { bubbles: true }));
    }
  });

  // ---- Right-click a resource row to create slots ----
  function snapRange(groupId, startDate, endDate) {
    var g = groups.get(groupId);
    var wh = (g && g.workingHours) || { startTime: '09:00', endTime: '17:30' };
    var sp = (wh.startTime || '09:00').split(':');
    var ep = (wh.endTime || '17:30').split(':');
    var s = new Date(startDate);
    var e = new Date(endDate || startDate);
    s.setHours(parseInt(sp[0], 10) || 0, parseInt(sp[1], 10) || 0, 0, 0);
    e.setHours(parseInt(ep[0], 10) || 0, parseInt(ep[1], 10) || 0, 0, 0);
    if (e <= s) { e = new Date(s.getTime() + 8 * 60 * 60 * 1000); }
    return { start: s.toISOString(), end: e.toISOString() };
  }

  function openCreate(key) {
    var url = createUrls[key];
    if (!url || !ctxCtx || !ctxCtx.userIds.length) return;
    var who = (ctxCtx.userIds.length > 1)
      ? 'batch_users=' + ctxCtx.userIds.join(',')
      : 'resource_id=' + parseInt(ctxCtx.userIds[0], 10);
    // The range tools also get the days clicked, so each person's own days
    // are cleared/tidied whatever their timezone.
    var days = (key === 'clear' || key === 'tidy')
      ? '&first_day=' + ctxCtx.firstDay + '&last_day=' + ctxCtx.lastDay
      : '';
    loadModalForm(url + '?' + who +
          '&start=' + encodeURIComponent(ctxCtx.startISO) +
          '&end=' + encodeURIComponent(ctxCtx.endISO) +
          days + createExtraParams);
  }

  // A Date's calendar day in the viewer's timezone, as YYYY-MM-DD.
  function localDay(d) {
    d = new Date(d);
    var pad = function (n) { return (n < 10 ? '0' : '') + n; };
    return d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate());
  }

  // Exposed for the Scheduling Assistant: open the phase booking modal prefilled
  // for a specific user + window (creates a tentative/"draft" slot via the same
  // create flow + logic checks). Replaces the assistant modal content.
  // jobId/phaseId pin the phase the suggestion was made for (the job page's own
  // createExtraParams only carries the job, which leaves the phase unselected).
  window.schedulerAssistantBook = function (userId, startISO, endISO, jobId, phaseId) {
    var url = createUrls.assign_phase;
    if (!url || !userId) return;
    var extra = (jobId && phaseId)
      ? '&job=' + parseInt(jobId, 10) + '&phase=' + parseInt(phaseId, 10)
      : createExtraParams;
    loadModalForm(url + '?resource_id=' + parseInt(userId, 10) +
          '&start=' + encodeURIComponent(startISO) +
          '&end=' + encodeURIComponent(endISO) +
          extra);
  };

  // Exposed for the Scheduling Assistant: refresh timeline + sidebar cards after
  // an assign/book action.
  window.schedulerAssistantRefresh = function () {
    loadSlots(); loadMembers(); refreshCards();
  };

  var ctxCtx = null;
  $.contextMenu({
    selector: '#vis-timeline',
    trigger: 'none',
    build: function () {
      return {
        callback: function (key) { openCreate(key); },
        items: {
          assign_phase: { name: 'Assign phase', icon: 'fas fa-cubes fs-8 me-2' },
          assign_project: { name: 'Assign project', icon: 'fas fa-diagram-project fs-8 me-2' },
          assign_internal: { name: 'Assign internal', icon: 'fas fa-briefcase fs-8 me-2' },
          add_comment: { name: 'Add comment', icon: 'fas fa-comment fs-8 me-2' },
          sep1: '---------',
          tidy: { name: 'Tidy up range', icon: 'fas fa-broom fs-8 me-2' },
          clear: { name: 'Clear range', icon: 'fas fa-eraser fs-8 me-2' }
        }
      };
    },
    position: function (opt) {
      opt.$menu.css({ top: ctxCtx ? ctxCtx.pageY : 0, left: ctxCtx ? ctxCtx.pageX : 0 });
    },
    events: { hide: function () { clearSelectionHighlight(); } }
  });

  // ctxCtx.userIds is the ordered list of selected resources (1 for a single row).
  function openMenuAt(userIds, startDate, endDate, pageX, pageY) {
    var r = snapRange(userIds[0], startDate, endDate);
    ctxCtx = { userIds: userIds, startISO: r.start, endISO: r.end,
               firstDay: localDay(startDate), lastDay: localDay(endDate || startDate),
               pageX: pageX, pageY: pageY };
    $('#vis-timeline').contextMenu({ x: pageX, y: pageY });
  }

  timeline.on('contextmenu', function (props) {
    if (readonly || props.group == null) return;
    props.event.preventDefault();
    openMenuAt([props.group], props.time, props.time, props.event.pageX, props.event.pageY);
  });

  // ---- Select mode: drag across rows + dates to choose a multi-resource range ----
  var selectMode = false;
  var sel = null;                 // { startGroup, startTime } while dragging
  var SEL_PREFIX = '__sel__';
  var selIds = [];
  var btnModePan = document.getElementById('btnModePan');
  var btnModeSelect = document.getElementById('btnModeSelect');

  function clearSelectionHighlight() {
    sel = null;
    if (selIds.length) { items.remove(selIds); selIds = []; }
  }

  function orderedGroupIds() {
    return groups.get()
      .sort(function (a, b) { return (a.order || 0) - (b.order || 0); })
      .map(function (g) { return g.id; });
  }

  function groupsBetween(g1, g2) {
    var ids = orderedGroupIds();
    var i1 = ids.indexOf(g1), i2 = ids.indexOf(g2);
    if (i1 < 0 || i2 < 0) return [g1];
    if (i1 > i2) { var t = i1; i1 = i2; i2 = t; }
    return ids.slice(i1, i2 + 1);
  }

  function paintSelection(groupIds, start, end) {
    if (selIds.length) { items.remove(selIds); selIds = []; }
    groupIds.forEach(function (gid) {
      var id = SEL_PREFIX + gid;
      selIds.push(id);
      items.add({ id: id, group: gid, start: start, end: end,
                  type: 'background', className: 'sched-selection' });
    });
  }

  function setSelectMode(on) {
    selectMode = on;
    timeline.setOptions({ moveable: !on });
    container.classList.toggle('selecting-mode', on);
    if (btnModeSelect) btnModeSelect.classList.toggle('active', on);
    if (btnModePan) btnModePan.classList.toggle('active', !on);
    if (!on) clearSelectionHighlight();
  }
  if (btnModePan) btnModePan.addEventListener('click', function () { setSelectMode(false); });
  if (btnModeSelect) btnModeSelect.addEventListener('click', function () { setSelectMode(true); });

  // Snap a raw drag (two arbitrary instants) to whole days. `start`/`endExclusive`
  // drive the highlight (full days); `lastDay` is the last selected day's midnight,
  // which snapRange turns into that day's working-hours end.
  function snapDays(a, b) {
    var lo = (a < b ? a : b), hi = (a < b ? b : a);
    return { start: startOfDay(lo), endExclusive: startOfNextDay(hi), lastDay: startOfDay(hi) };
  }

  timeline.on('mouseDown', function (props) {
    if (readonly || !selectMode) return;
    if (props.event.button !== 0) return;
    if (props.group == null || props.item != null) return;
    clearSelectionHighlight();
    sel = { startGroup: props.group, startTime: props.time };
    var d = snapDays(props.time, props.time);
    paintSelection([props.group], d.start, d.endExclusive);
  });

  timeline.on('mouseMove', function (props) {
    if (!selectMode || !sel || props.time == null) return;
    var d = snapDays(sel.startTime, props.time);
    var gids = (props.group != null) ? groupsBetween(sel.startGroup, props.group) : [sel.startGroup];
    paintSelection(gids, d.start, d.endExclusive);
  });

  timeline.on('mouseUp', function (props) {
    if (!selectMode || !sel) return;
    var d = snapDays(sel.startTime, (props.time || sel.startTime));
    var gids = (props.group != null) ? groupsBetween(sel.startGroup, props.group) : [sel.startGroup];
    sel = null;
    openMenuAt(gids, d.start, d.lastDay, props.event.pageX, props.event.pageY);
  });

  // ---- Force vis to re-render window-spanning items ----
  // vis-timeline 7.7.3's per-group visible-item optimisation (Group._updateItemsInRange)
  // MISSES range items that span the ENTIRE window — i.e. start before the left edge AND
  // end past the right edge. Its fast path locates visible items with a binary search over
  // the byEnd array using a comparator that isn't monotonic in that array's sort order, so
  // for a fully-spanning item the search can return "not found" and the bar is dropped. vis
  // only avoids this by running an exhaustive scan, which it arms (emitting 'checkRangedItems')
  // ONLY when Range.setRange sees a fully-disjoint range jump — never on a smooth pan and,
  // crucially, never on a vertical scroll (which re-renders groups with no range change).
  // Result: a multi-month booking renders while one of its ends is on screen, then vanishes
  // once its row is scrolled out of view and back (re-render via the buggy fast path).
  // Re-arm that exhaustive scan ourselves. armRanged() just sets the per-group flag;
  // the NEXT redraw consumes it. vis already redraws on wheel/scroll/pan, so we lean on
  // that redraw rather than forcing our own — the trick is to arm the flag BEFORE vis
  // redraws. Vertical scroll/zoom is wheel- or scrollbar-driven and vis's handlers run in
  // the bubble phase, so a CAPTURE-phase listener on the container runs first and the flag
  // is set in time (no extra redraw, so scrolling stays smooth). forceRanged() is the
  // heavier variant (arm + our own rAF redraw) reserved for settle points that aren't
  // otherwise followed by a vis redraw (drag end, resize, first paint of a hidden tab).
  function armRanged() {
    var b = timeline.body;
    if (b && b.emitter) b.emitter.emit('checkRangedItems');
  }
  var rangedRaf = null;
  function forceRanged() {
    armRanged();
    if (rangedRaf) return;
    rangedRaf = requestAnimationFrame(function () { rangedRaf = null; timeline.redraw(); });
  }
  // Vertical scroll (wheel + scrollbar drag) re-renders groups with no range event.
  // Capture phase => we arm the flag before vis's own scroll/wheel redraw consumes it.
  // 'scroll' doesn't bubble, but capture-phase listeners still receive it from descendants.
  ['wheel', 'mousewheel', 'DOMMouseScroll', 'scroll'].forEach(function (ev) {
    container.addEventListener(ev, armRanged, true);
  });

  // ---- Refetch on pan/zoom (infinite scroll on time) ----
  var debounceTimer = null;
  timeline.on('rangechanged', function () {
    chooseAxisScale();
    pruneFar();
    renderUnloaded();
    forceRanged();   // settle: guarantee the final frame shows spanning bars
    clearTimeout(debounceTimer);
    debounceTimer = setTimeout(loadSlots, 250);
  });
  var unloadedRaf = null;
  timeline.on('rangechange', function () {
    armRanged();     // vis redraws each pan frame; arming lets that redraw show spanning bars
    if (unloadedRaf) return;
    unloadedRaf = requestAnimationFrame(function () {
      unloadedRaf = null;
      chooseAxisScale();
      renderUnloaded();
    });
  });

  // ---- Toolbar controls ----
  function on(id, fn) { var el = document.getElementById(id); if (el) el.addEventListener('click', fn); }
  on('btnZoomIn',  function () { timeline.zoomIn(0.5); });
  on('btnZoomOut', function () { timeline.zoomOut(0.5); });
  // Fit to the DATA AVAILABLE (backend bounds), not the loaded buffer — fitting
  // to the buffer makes repeated Fit creep outward as more data streams in.
  function fitToData() {
    loading(true);
    var url = v1Url(V1.bounds);
    $.ajax({
      url: url, method: 'GET',
      success: function (b) {
        if (b && b.start && b.end) {
          var s = new Date(b.start), e = new Date(b.end);
          var pad = 3 * 24 * 60 * 60 * 1000;   // 3 days each side
          timeline.setWindow(new Date(s.getTime() - pad), new Date(e.getTime() + pad));
        } else {
          timeline.fit();   // no data — fall back
        }
      },
      complete: function () { loading(false); }
    });
  }
  on('btnFit', fitToData);

  // ---- Export (global view): current filter across the LOADED range ----
  if (CFG.exportUrl) {
    var grpExport = document.getElementById('grpExport');
    if (grpExport) grpExport.hidden = false;
    on('btnExport', function () {
      var s, en;
      if (loadedRanges.length) {
        s = new Date(loadedRanges[0][0]);
        en = new Date(loadedRanges[loadedRanges.length - 1][1]);
      } else {
        // Nothing fetched yet — use the same buffer loadSlots() would request.
        var w = timeline.getWindow();
        var span = w.end - w.start;
        s = new Date(w.start.getTime() - span);
        en = new Date(w.end.getTime() + span);
      }
      loading(true);
      var exportUrl = buildUrl(CFG.exportUrl, s.toISOString(), en.toISOString());
      if (!showOthers) exportUrl += '&hide_unfocused=1';   // the "clean" export
      fetch(exportUrl, { credentials: 'same-origin' })
        .then(function (resp) {
          if (!resp.ok) {
            return resp.text().then(function (msg) { throw new Error(msg || resp.statusText); });
          }
          var cd = resp.headers.get('Content-Disposition') || '';
          var m = /filename="([^"]+)"/.exec(cd);
          return resp.blob().then(function (blob) {
            var a = document.createElement('a');
            a.href = URL.createObjectURL(blob);
            a.download = m ? m[1] : 'schedule.xlsx';
            document.body.appendChild(a);
            a.click();
            setTimeout(function () { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
          });
        })
        .catch(function (err) { Swal.fire('Export failed', escapeHtml(err.message), 'error'); })
        .finally(function () { loading(false); });
    });
  }
  on('btnToday',   function () {
    var n = new Date();
    timeline.setWindow(new Date(n.getTime() - 7 * 24 * 60 * 60 * 1000),
                       new Date(n.getTime() + 35 * 24 * 60 * 60 * 1000));
  });
  Array.prototype.forEach.call(document.querySelectorAll('[data-zoom-weeks]'), function (btn) {
    btn.addEventListener('click', function () {
      var weeks = parseInt(btn.getAttribute('data-zoom-weeks'), 10);
      var center = new Date();
      var half = weeks * 7 * 24 * 60 * 60 * 1000 / 2;
      timeline.setWindow(new Date(center.getTime() - half), new Date(center.getTime() + half));
    });
  });

  // ---- Show/hide "other" (unhighlighted) slots ----
  // Job/phase views: slots outside the job/phase. Global view: slots outside the
  // job/phase/client/project filters — the toggle only appears while one is set.
  var refreshOthersToggle = function () {};
  (function () {
    var grp = document.getElementById('grpToggleOthers');
    if (!grp) return;
    var btn = document.getElementById('btnToggleOthers');
    var icon = document.getElementById('btnToggleOthersIcon');
    var what = isGlobal ? "outside your job/phase/client/project filters" : "that aren't part of this job/phase";
    function paint() {
      btn.classList.toggle('active', showOthers);
      if (icon) icon.className = (showOthers ? 'fas fa-eye' : 'fas fa-eye-slash') + ' me-1';
      btn.title = (showOthers ? 'Hide' : 'Show') + ' slots ' + what +
        (showOthers ? ' for a clean view (and export)' : '');
    }
    function setShowOthers(val) {
      showOthers = val;
      if (!isGlobal) localStorage.setItem('sched-show-others', showOthers ? '1' : '0');
      paint();
      paintHiddenBanner(null);
      loadSlots();
    }
    refreshOthersToggle = function () {
      var available = !isGlobal || focusFilterActive();
      grp.hidden = !available;
      // Nothing is unhighlighted without a focus filter — never leave slots hidden.
      if (!available && !showOthers) setShowOthers(true);
    };
    paint();
    refreshOthersToggle();
    paintHiddenBanner(null);
    btn.addEventListener('click', function () { setShowOthers(!showOthers); });
    var showAll = document.getElementById('btnShowHidden');
    if (showAll) showAll.addEventListener('click', function () { setShowOthers(true); });
  })();

  // Hide the "default view" pill/note — the user is now on a custom (non-default) view.
  function hideDefaultViewIndicator() {
    $('#defaultViewPill, #defaultFilterNote').addClass('d-none');
  }

  // ---- Live filtering: apply the offcanvas form without a full page reload (global) ----
  $('#settings-offcanvas').on('submit', 'form', function (e) {
    e.preventDefault();
    // serialize() never includes the _dv marker (it's a URL param, not a form field),
    // so the applied view is now a custom one — drop the default-view indicator.
    filterParams = $(this).serialize();
    history.replaceState(null, '', filterParams ? '?' + filterParams : location.pathname);
    refreshOthersToggle();
    hideDefaultViewIndicator();
    groups.clear();
    items.clear();
    resetLoadedRanges();
    loadMembers();
    loadSlots();
    var oc = bootstrap.Offcanvas.getInstance(document.getElementById('settings-offcanvas'));
    if (oc) oc.hide();
    return false;
  });

  // ---- Personal default view: save / clear (global) ----
  $(document).on('click', '#saveDefaultFilter', function () {
    if (!CFG.setDefaultUrl) return;
    $.post(CFG.setDefaultUrl, {
      filter: $('#settings-offcanvas form').serialize(),
      csrfmiddlewaretoken: csrf
    }).done(function () {
      $('#clearDefaultFilter').removeClass('d-none');
      Swal.fire({ toast: true, position: 'top-end', icon: 'success', title: 'Saved as your default view', showConfirmButton: false, timer: 2500 });
    }).fail(function () {
      Swal.fire('Error', 'Could not save your default view.', 'error');
    });
  });
  $(document).on('click', '#clearDefaultFilter', function () {
    if (!CFG.clearDefaultUrl) return;
    $.post(CFG.clearDefaultUrl, { csrfmiddlewaretoken: csrf }).done(function () {
      $('#clearDefaultFilter').addClass('d-none');
      hideDefaultViewIndicator();
      Swal.fire({ toast: true, position: 'top-end', icon: 'success', title: 'Default view cleared', showConfirmButton: false, timer: 2500 });
    }).fail(function () {
      Swal.fire('Error', 'Could not clear your default view.', 'error');
    });
  });

  // ---- Sidebar schedule tools (job/phase-scoped pages only) ----
  // Clear schedule (all / by user / by role)
  $(document).on('click', '.js-clear-schedule', function (e) {
    e.preventDefault();
    if (!CFG.clearUrl) return;
    var clearType = $(this).data('clear-type') || 'all';
    var clearId = $(this).data('clear-id') || '';
    $.ajax({
      url: CFG.clearUrl + '?clear_type=' + clearType + '&clear_id=' + clearId,
      type: 'get', dataType: 'json',
      success: function (data) {
        if (data.count === 0) { Swal.fire('Nothing to clear', 'No matching timeslots found.', 'info'); return; }
        Swal.fire({
          title: 'Clear Schedule',
          html: 'Are you sure you want to clear <strong>' + data.count + '</strong> timeslot' + (data.count !== 1 ? 's' : '') + '?<br><span class="text-body-secondary">' + data.description + '</span>',
          icon: 'warning', showCancelButton: true, confirmButtonText: 'Clear', confirmButtonColor: '#e63757'
        }).then(function (result) {
          if (!result.isConfirmed) return;
          $.ajax({
            url: CFG.clearUrl, type: 'POST', dataType: 'json',
            data: { clear_type: clearType, clear_id: clearId, csrfmiddlewaretoken: csrf },
            success: function (data) {
              if (data.form_is_valid) {
                var cleared = $('<div>').text(data.deleted + ' timeslot' + (data.deleted !== 1 ? 's' : '') + ' removed.');
                if (data.date_changes && data.date_changes.length) {
                  var ul = $('<ul class="text-start fs-9 mt-3 mb-0">');
                  data.date_changes.forEach(function (line) { ul.append($('<li>').text(line)); });
                  cleared.append($('<p class="fs-9 mt-3 mb-0 fw-semibold text-start">').text('Phase dates updated:'), ul);
                }
                Swal.fire({title: 'Cleared', html: cleared[0], icon: 'success'});
                loadSlots(); loadMembers(); refreshCards();
              } else { Swal.fire('Error', 'Something went wrong.', 'error'); }
            }
          });
        });
      }
    });
  });

  // Schedule tools (reassign / shift / swap / onsite) — load modal
  $(document).on('click', '.js-load-schedule-tool, .js-load-move-slots-form', function (e) {
    e.preventDefault();
    var btn = $(this);
    loadModalForm(btn.attr('data-url'));
  });
  // Schedule tools — submit
  $('#mainModal').on('submit', '.js-schedule-tool-form', function () {
    var form = $(this);
    var btn = form.find('button[type="submit"]');
    if (form.data('submitting')) return false;
    form.data('submitting', true);
    btn.prop('disabled', true);
    $.ajax({
      url: form.attr('action'), data: form.serialize(), type: form.attr('method'), dataType: 'json',
      success: function (data) {
        if (data.form_is_valid) {
          $('#mainModal').modal('hide');
          loadSlots(); loadMembers(); refreshCards();
          var msg = data.message || ((data.moved || 0) + ' timeslot' + (data.moved !== 1 ? 's' : '') + ' moved.');
          Swal.fire('Done', msg, 'success');
        } else if (data.logic_checks_failed) {
          // Overlap at the destination: confirm ("Save anyway" + optional
          // reason) and resubmit with force, or explain why it's blocked.
          form.data('submitting', false); btn.prop('disabled', false);
          window.schedulerResponse(data, {
            resubmit: function (f, reason) {
              form.find('input[name="force"], input[name="override_reason"]').remove();
              $('<input>').attr({ type: 'hidden', name: 'force', value: '1' }).appendTo(form);
              $('<input>').attr({ type: 'hidden', name: 'override_reason', value: reason || '' }).appendTo(form);
              form.trigger('submit');
            }
          });
        } else {
          form.data('submitting', false);
          $('#mainModalContent').html(data.html_form);
        }
      },
      error: function () {
        form.data('submitting', false); btn.prop('disabled', false);
        Swal.fire('Error', 'Something went wrong. Please try again.', 'error');
      }
    });
    return false;
  });

  // Add a user row to the scoped schedule (via the include_user param the
  // scoped members/slots endpoints honour).
  $(document).on('click', '#addUserToResource', function () {
    $('#id_user > option:selected').each(function () {
      if (this.value) filterParams += (filterParams ? '&' : '') + 'include_user=' + encodeURIComponent(this.value);
    });
    loadMembers();
    loadSlots();
    $('#addUserModal').modal('hide');
  });

  // Job/phase-scoped views open fitted to their data range rather than the
  // fixed today-centred window; the global scheduler keeps the today default.
  var scopedFit = (CFG.scope && CFG.scope !== 'global');
  var didScopedFit = false;

  // Redraw hook for embedding in an initially-hidden container (e.g. a Bootstrap
  // tab), where vis first renders at zero width. Call after the tab is shown.
  // Read-only embeds can't fit-to-data until they're visible, so do it on first reveal.
  window.__schedRedraw = function () {
    fitHeight();
    armRanged();     // arm before the redraw below so first paint keeps window-spanning bars
    timeline.redraw();
    if (scopedFit && !didScopedFit) { didScopedFit = true; fitToData(); }
  };

  // =====================================================================
  // Version control (history + revert + Ctrl+Z) & live delta updates
  //   Every scheduler mutation commits one ScheduleAction on the server. The
  //   history panel lists them; revert/undo POST back; and open viewers of the
  //   same scope receive the action as a delta (WebSocket, else a ?since= poll)
  //   and apply it to the vis DataSet by pk — no full reload for observers.
  // =====================================================================
  var HIST = {
    listUrl: V1.actions,
    revertUrl: CFG.revertUrl,
    undoUrl: CFG.undoUrl,
    sinceUrl: V1.deltas
  };

  // Scope identifiers passed to the history/since endpoints & revert/undo bodies.
  function scopeData() {
    if (CFG.scope === 'job' && CFG.scopeId) return { job: CFG.scopeId };
    if (CFG.scope === 'phase' && CFG.scopeId) return { phase: CFG.scopeId };
    return {};
  }
  function scopeQuery() {
    var d = scopeData(), parts = [];
    for (var k in d) { if (d[k]) parts.push(k + '=' + encodeURIComponent(d[k])); }
    return parts.join('&');
  }

  function relTime(iso) {
    var then = new Date(iso).getTime();
    if (isNaN(then)) return '';
    var s = Math.round((Date.now() - then) / 1000);
    if (s < 60) return 'just now';
    var m = Math.round(s / 60); if (m < 60) return m + 'm ago';
    var h = Math.round(m / 60); if (h < 24) return h + 'h ago';
    var d = Math.round(h / 24); return d + 'd ago';
  }

  var ACTION_ICONS = {
    CREATE: 'fa-plus', UPDATE: 'fa-pen', DELETE: 'fa-trash',
    MOVE: 'fa-arrows-left-right', CLEAR: 'fa-eraser', BATCH: 'fa-layer-group',
    REVERT: 'fa-rotate-left'
  };

  function renderHistory(actions) {
    var $list = $('#sched-history-list');
    if (!$list.length) return;
    if (!actions.length) {
      $list.html('<p class="text-body-secondary small p-3 mb-0">No schedule changes recorded yet.</p>');
      return;
    }
    var html = actions.map(function (a) {
      var icon = ACTION_ICONS[a.action_type] || 'fa-clock-rotate-left';
      var revertBtn = a.can_revert
        ? '<button class="btn btn-sm btn-phoenix-secondary js-revert-action" data-action-id="' + a.id + '" title="Revert this change"><span class="fas fa-rotate-left me-1"></span>Revert</button>'
        : (a.reverted ? '<span class="badge badge-phoenix badge-phoenix-secondary">reverted</span>' : '');
      return '' +
        '<div class="d-flex align-items-start gap-2 px-3 py-2 border-bottom border-translucent' + (a.reverted ? ' opacity-50' : '') + '">' +
          '<span class="fas ' + icon + ' fs-9 text-body-secondary mt-1"></span>' +
          '<div class="flex-1 min-w-0">' +
            '<div class="fw-semibold fs-9 text-truncate" title="' + escapeHtml(a.summary) + '">' +
              (a.forced ? '<span class="fas fa-triangle-exclamation text-warning me-1" title="Saved past a warning"></span>' : '') +
              escapeHtml(a.summary) + '</div>' +
            (a.forced && a.override_reason
              ? '<div class="fs-10 text-warning-emphasis text-wrap">Reason: ' + escapeHtml(a.override_reason) + '</div>'
              : '') +
            '<div class="text-body-secondary fs-10">' + escapeHtml(a.actor) + ' · ' + relTime(a.created) + '</div>' +
          '</div>' +
          '<div class="ms-auto">' + revertBtn + '</div>' +
        '</div>';
    }).join('');
    $list.html(html);
  }

  function loadHistory() {
    if (!HIST.listUrl) return;
    var q = scopeQuery();
    $.get(HIST.listUrl + (q ? '?' + q : ''), function (data) {
      renderHistory((data || []).map(v1Action));
    });
  }

  function afterCommit() {
    // The actor reconciles authoritatively; observers get the delta broadcast.
    loadHistory();
    if (!liveConnected) { loadSlots(); loadMembers(); }
    refreshCards();
  }

  function revertAction(id) {
    if (!HIST.revertUrl) return;
    loading(true);
    $.ajax({
      url: HIST.revertUrl, type: 'POST', dataType: 'json',
      data: $.extend({ pk: id, csrfmiddlewaretoken: csrf }, scopeData()),
      success: function (resp) {
        if (resp && resp.ok) { afterCommit(); }
        else { Swal.fire('Cannot revert', (resp && resp.error) || 'The change could not be reverted.', 'warning'); }
      },
      error: function () { Swal.fire('Error', 'Something went wrong reverting the change.', 'error'); },
      complete: function () { loading(false); }
    });
  }

  function undoLast() {
    if (!HIST.undoUrl) return;
    $.ajax({
      url: HIST.undoUrl, type: 'POST', dataType: 'json',
      data: $.extend({ csrfmiddlewaretoken: csrf }, scopeData()),
      success: function (resp) {
        if (resp && resp.ok) { afterCommit(); }
      }
    });
  }

  $(document).on('click', '#btnHistory', function () { loadHistory(); });
  $(document).on('click', '.js-revert-action', function () {
    revertAction($(this).data('action-id'));
  });
  $(document).on('shown.bs.offcanvas', '#history-offcanvas', loadHistory);

  // Ctrl/⌘+Z reverts the current user's most-recent own change in this scope.
  if (!readonly) {
    document.addEventListener('keydown', function (e) {
      if (!(e.ctrlKey || e.metaKey) || e.shiftKey || e.altKey) return;
      if (e.key !== 'z' && e.key !== 'Z') return;
      var t = e.target || {};
      var tag = (t.tagName || '').toLowerCase();
      if (tag === 'input' || tag === 'textarea' || tag === 'select' || t.isContentEditable) return;
      if ($('.modal.show').length) return;
      e.preventDefault();
      undoLast();
    });
  }

  // ---- Live delta application (observer side) ----
  var appliedActions = {};      // action_ids applied here (echo suppression)
  var refreshTimer = null;
  function refreshDebounced() {
    clearTimeout(refreshTimer);
    refreshTimer = setTimeout(function () { refreshCards(); loadMembers(); loadHistory(); }, 400);
  }

  function applyDelta(delta) {
    if (!delta) return;
    if (delta.action_id) {
      if (appliedActions[delta.action_id]) return;   // already applied (own echo)
      appliedActions[delta.action_id] = true;
    }
    var touched = false;
    (delta.upserts || []).forEach(function (e) {
      // Skip background/holiday rows we didn't originate here.
      var mapped = mapEvent(e);
      items.update(mapped);
      touched = true;
    });
    (delta.removals || []).forEach(function (r) {
      var vid = (r.is_comment ? 'cmt-' : 'slot-') + r.id;
      if (items.get(vid)) { items.remove(vid); touched = true; }
    });
    if (touched) refreshDebounced();
  }

  // ---- WebSocket transport (with ?since= polling fallback) ----
  var liveConnected = false;
  var ws = null;
  var pollTimer = null;
  var lastPoll = new Date().toISOString();
  var wsRetry = null;

  function signedOut() { return !!(window.Chaotica && Chaotica.sessionIsExpired); }

  // Signed out (templates/js/session.js): stop polling and reconnecting.
  document.addEventListener('chaotica:session-expired', function () {
    stopPolling();
    clearTimeout(wsRetry);
    if (ws) { try { ws.close(); } catch (e) {} }
  });

  function startPolling() {
    if (pollTimer || !HIST.sinceUrl || signedOut()) return;
    pollTimer = setInterval(function () {
      var q = scopeQuery();
      $.get(HIST.sinceUrl + '?since=' + encodeURIComponent(lastPoll) + (q ? '&' + q : ''),
        function (data) {
          if (!data) return;
          (data.deltas || []).map(v1Delta).forEach(applyDelta);
          if (data.now) lastPoll = data.now;
        });
    }, 5000);
  }
  function stopPolling() { if (pollTimer) { clearInterval(pollTimer); pollTimer = null; } }

  function connectWs() {
    if (signedOut()) return;
    if (!CFG.wsUrl || !('WebSocket' in window)) { startPolling(); return; }
    var proto = location.protocol === 'https:' ? 'wss://' : 'ws://';
    try { ws = new WebSocket(proto + location.host + CFG.wsUrl); }
    catch (err) { startPolling(); return; }
    ws.onopen = function () { liveConnected = true; stopPolling(); };
    ws.onmessage = function (ev) {
      try {
        var msg = JSON.parse(ev.data);
        if (msg && msg.type === 'delta') applyDelta(msg.delta);
      } catch (e) { /* ignore malformed frames */ }
    };
    ws.onclose = function (ev) {
      liveConnected = false;
      if (signedOut()) return;
      if (ev && ev.code === 4401 && window.Chaotica && Chaotica.checkSession) {
        Chaotica.checkSession();
      }
      startPolling();                       // degrade to polling while disconnected
      clearTimeout(wsRetry);
      wsRetry = setTimeout(connectWs, 8000); // and keep trying to restore the socket
    };
    ws.onerror = function () { try { ws.close(); } catch (e) {} };
  }
  connectWs();

  // ---- Initial load ----
  loadMembers();
  loadSlots();
  // Editable scoped pages (not hidden in a tab) can fit immediately; read-only
  // embeds defer to __schedRedraw above once their tab is shown.
  if (scopedFit && !embedded) { didScopedFit = true; fitToData(); }
})();
