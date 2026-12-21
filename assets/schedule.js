(function () {
    const MONTH_NAMES = [
        'January', 'February', 'March', 'April', 'May', 'June',
        'July', 'August', 'September', 'October', 'November', 'December'
    ];
    const MONTH_SHORT = [
        'Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun',
        'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'
    ];
    const DOW_SHORT = ['Su', 'Mo', 'Tu', 'We', 'Th', 'Fr', 'Sa'];
    const DOW_HEADER = ['SUN', 'MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT'];
    const LEVEL_LABELS = {
        0: 'No service',
        1: 'Very low',
        2: 'Reduced',
        3: 'Normal',
        4: 'High',
        5: 'Peak',
    };

    window._gtfsScheduleCache = window._gtfsScheduleCache || {};
    window._gtfsScheduleAbort = null;
    window._gtfsDayAbort = null;

    const uiState = {
        sessionId: null,
        prefix: null,
        version: null,
        calData: null,
        dayData: null,
        view: 'year', // 'year' | 'month' | 'day'
        year: new Date().getFullYear(),
        month: new Date().getMonth() + 1,
        date: null,
        zoom: 'fit', // 'fit' | '1x' | '2x' | '3x'
        useRouteColors: true,
        selectedRoutes: null, // array of route_ids or null for default
        routeSearch: '',
        qaExpanded: true,
        pausedExpanded: false,
    };

    function escHtml(s) {
        return String(s == null ? '' : s)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    function pad2(n) {
        return n < 10 ? '0' + n : '' + n;
    }

    function fmtYmd(y, m, d) {
        return `${y}-${pad2(m)}-${pad2(d)}`;
    }

    function contrastText(hex) {
        const clean = String(hex || '').replace('#', '');
        if (clean.length !== 6) return '#ffffff';
        const r = parseInt(clean.slice(0, 2), 16);
        const g = parseInt(clean.slice(2, 4), 16);
        const b = parseInt(clean.slice(4, 6), 16);
        const lum = (0.299 * r + 0.587 * g + 0.114 * b) / 255;
        return lum > 0.62 ? '#0f172a' : '#ffffff';
    }

    function formatHourTick(h) {
        const mod = h % 24;
        const suffix = h >= 24 ? ' (+1d)' : '';
        if (mod === 0) return `12 AM${suffix}`;
        if (mod < 12) return `${mod} AM${suffix}`;
        if (mod === 12) return `12 PM${suffix}`;
        return `${mod - 12} PM${suffix}`;
    }

    function todayYmd() {
        const now = new Date();
        return fmtYmd(now.getFullYear(), now.getMonth() + 1, now.getDate());
    }

    function ensurePopover() {
        let el = document.getElementById('gtfs-schedule-popover');
        if (!el) {
            el = document.createElement('div');
            el.id = 'gtfs-schedule-popover';
            document.body.appendChild(el);
        }
        return el;
    }

    function showPopover(ev, htmlContent) {
        const el = ensurePopover();
        el.innerHTML = htmlContent;
        el.style.display = 'block';
        movePopover(ev);
    }

    function movePopover(ev) {
        const el = document.getElementById('gtfs-schedule-popover');
        if (!el || el.style.display === 'none') return;
        const pad = 14;
        const rect = el.getBoundingClientRect();
        let left = ev.clientX + pad;
        let top = ev.clientY + pad;
        if (left + rect.width + 8 > window.innerWidth) {
            left = Math.max(8, ev.clientX - rect.width - pad);
        }
        if (top + rect.height + 8 > window.innerHeight) {
            top = Math.max(8, ev.clientY - rect.height - pad);
        }
        el.style.left = left + 'px';
        el.style.top = top + 'px';
    }

    function hidePopover() {
        const el = document.getElementById('gtfs-schedule-popover');
        if (el) el.style.display = 'none';
    }

    function buildDayPopoverHtml(dStr, info) {
        const dt = new Date(dStr + 'T12:00:00');
        const dateLabel = dt.toLocaleDateString('en-US', {
            weekday: 'short', month: 'short', day: 'numeric', year: 'numeric'
        });
        const lvlLabel = LEVEL_LABELS[info.level] || 'Normal';
        const vsPct = Number(info.vs_pct || 0);
        const vsStr = info.typical > 0
            ? (vsPct > 0 ? `+${vsPct}%` : `${vsPct}%`)
            : 'n/a';
        const holHtml = info.holiday
            ? `<div style="margin-bottom:6px;"><span class="sched-holiday-pill">★ ${escHtml(info.holiday.name)}</span></div>`
            : '';
        const excLines = [];
        if (info.added_trips > 0) {
            const addIds = (info.added_sids || []).join(', ');
            excLines.push(`<div style="color:#16a34a;">Added${addIds ? ` (${escHtml(addIds)})` : ''}</div><div style="color:#16a34a;font-weight:700;">+${info.added_trips.toLocaleString()} trips</div>`);
        }
        if (info.removed_trips > 0) {
            const remIds = (info.removed_sids || []).join(', ');
            excLines.push(`<div style="color:#ef4444;">Removed${remIds ? ` (${escHtml(remIds)})` : ''}</div><div style="color:#ef4444;font-weight:700;">-${info.removed_trips.toLocaleString()} trips</div>`);
        }
        return `
            <div class="sched-pop-title">${escHtml(dateLabel)}</div>
            ${holHtml}
            <div class="sched-pop-grid">
                <div class="sched-pop-muted">Service level</div><div style="font-weight:700;">${escHtml(lvlLabel)}</div>
                <div class="sched-pop-muted">Trips</div><div style="font-weight:700;">${Number(info.trips || 0).toLocaleString()}</div>
                <div class="sched-pop-muted">Routes</div><div>${Number(info.routes || 0).toLocaleString()}</div>
                <div class="sched-pop-muted">Active services</div><div>${Number(info.services || 0).toLocaleString()}</div>
                <div class="sched-pop-muted">vs typical day</div><div>${escHtml(vsStr)}</div>
                ${excLines.join('')}
            </div>
            <div class="sched-pop-hint">Click to open route trip timeline</div>
        `;
    }

    function renderLegend() {
        return `
            <div class="sched-legend">
                <strong>SERVICE LEVEL</strong>
                <span class="sched-legend-item"><i class="sched-legend-swatch sched-lvl-0"></i>No service</span>
                <span class="sched-legend-item"><i class="sched-legend-swatch sched-lvl-1"></i>Very low</span>
                <span class="sched-legend-item"><i class="sched-legend-swatch sched-lvl-2"></i>Reduced</span>
                <span class="sched-legend-item"><i class="sched-legend-swatch sched-lvl-3"></i>Normal</span>
                <span class="sched-legend-item"><i class="sched-legend-swatch sched-lvl-4"></i>High</span>
                <span class="sched-legend-item"><i class="sched-legend-swatch sched-lvl-5"></i>Peak</span>
                <span style="opacity:0.4;">|</span>
                <strong>EXCEPTIONS &amp; HOLIDAYS</strong>
                <span class="sched-legend-item"><i class="sched-exc-mark added" style="position:static;display:inline-block;"></i>Added</span>
                <span class="sched-legend-item"><i class="sched-exc-mark removed" style="position:static;display:inline-block;"></i>Removed</span>
                <span class="sched-legend-item"><i class="sched-exc-mark mixed" style="position:static;display:inline-block;"></i>Mixed</span>
                <span class="sched-legend-item"><span class="sched-holiday-star">★</span>Holiday</span>
                <span style="opacity:0.4;">|</span>
                <strong>COVERAGE</strong>
                <span class="sched-legend-item"><i class="sched-legend-swatch" style="box-shadow:inset 0 0 0 2px #f59e0b;border:none;"></i>Start</span>
                <span class="sched-legend-item"><i class="sched-legend-swatch" style="box-shadow:inset 0 0 0 2px #ef4444;border:none;"></i>End</span>
            </div>
        `;
    }

    function renderQaBanner(cal) {
        const qa = cal.qa_alerts || {};
        const zeroDays = qa.zero_days || [];
        const spikeDays = qa.spike_days || [];
        const dropDays = qa.drop_days || [];
        const unhandledHols = qa.unhandled_holidays || [];
        const totalIssues = zeroDays.length + spikeDays.length + dropDays.length + unhandledHols.length + (qa.span_clamped ? 1 : 0);

        if (totalIssues === 0) {
            return `
                <div class="sched-qa-banner clean">
                    <div class="sched-qa-header">
                        <span class="sched-qa-title">✓ Calendar Health: No 0-trip gap days, unhandled holidays, or unexpected service spikes detected (${escHtml(cal.start_date)} to ${escHtml(cal.end_date)}).</span>
                    </div>
                </div>
            `;
        }

        const chips = [];
        unhandledHols.slice(0, 6).forEach((item) => {
            chips.push(`<button class="sched-qa-chip holiday" data-jump-date="${escHtml(item.date)}">★ No holiday exc: ${escHtml(item.name)} (${escHtml(item.date)})</button>`);
        });
        zeroDays.slice(0, 8).forEach((d) => {
            chips.push(`<button class="sched-qa-chip warn" data-jump-date="${escHtml(d)}">0 trips: ${escHtml(d)}</button>`);
        });
        if (zeroDays.length > 8) {
            chips.push(`<span class="sched-chip">+${zeroDays.length - 8} more 0-trip days</span>`);
        }
        spikeDays.slice(0, 6).forEach((item) => {
            chips.push(`<button class="sched-qa-chip spike" data-jump-date="${escHtml(item.date)}">+${item.vs_pct}% spike: ${escHtml(item.date)}</button>`);
        });
        dropDays.slice(0, 6).forEach((item) => {
            chips.push(`<button class="sched-qa-chip warn" data-jump-date="${escHtml(item.date)}">${item.vs_pct}% drop: ${escHtml(item.date)}</button>`);
        });
        if (qa.span_clamped) {
            chips.push(`<span class="sched-chip">Span clamped to 730 days</span>`);
        }

        return `
            <div class="sched-qa-banner">
                <div class="sched-qa-header">
                    <span class="sched-qa-title">⚠ Service Calendar QA: ${zeroDays.length} zero-trip day(s), ${unhandledHols.length} unhandled holiday(s), ${spikeDays.length} spike(s) (≥+25%), ${dropDays.length} unexplained drop(s) (≤-25%)</span>
                    <button class="sched-btn" data-toggle-qa="1">${uiState.qaExpanded ? 'Hide Details' : 'Show Details'}</button>
                </div>
                ${uiState.qaExpanded ? `<div class="sched-qa-items">${chips.join('')}</div>` : ''}
            </div>
        `;
    }

    function renderToolbar(cal) {
        const sm = cal.summary || {};
        const years = cal.years || [uiState.year];
        const yIdx = years.indexOf(uiState.year);
        const hols = cal.holidays_in_span || [];

        let navHtml = '';
        if (uiState.view === 'year') {
            navHtml = `
                <button class="sched-btn" data-nav="prev-year" ${yIdx <= 0 ? 'disabled' : ''}>◀ Prev Year</button>
                <span class="sched-title-pill">${uiState.year}</span>
                <button class="sched-btn" data-nav="next-year" ${yIdx < 0 || yIdx >= years.length - 1 ? 'disabled' : ''}>Next Year ▶</button>
            `;
        } else if (uiState.view === 'month') {
            navHtml = `
                <button class="sched-btn" data-nav="to-year">◀ Back to Year</button>
                <button class="sched-btn" data-nav="prev-month">◀</button>
                <span class="sched-title-pill">${escHtml(MONTH_NAMES[uiState.month - 1])} ${uiState.year}</span>
                <button class="sched-btn" data-nav="next-month">▶</button>
            `;
        } else {
            navHtml = `
                <button class="sched-btn" data-nav="to-month">◀ Back to Month</button>
                <button class="sched-btn" data-nav="prev-day">◀ Prev Day</button>
                <span class="sched-title-pill">${escHtml(uiState.date || cal.default_date || '')}</span>
                <button class="sched-btn" data-nav="next-day">Next Day ▶</button>
            `;
        }

        const curDateVal = uiState.date || cal.default_date || cal.start_date || '';
        const holidaySelectHtml = hols.length > 0 ? `
            <select class="sched-select" data-holiday-select="1" title="Jump to a holiday in feed span">
                <option value="">★ Jump to holiday (${hols.length})...</option>
                ${hols.map((h) => {
                    const vsStr = h.vs_pct ? `, ${h.vs_pct > 0 ? '+' : ''}${h.vs_pct}%` : '';
                    const sel = uiState.view === 'day' && uiState.date === h.date ? 'selected' : '';
                    return `<option value="${escHtml(h.date)}" ${sel}>★ ${escHtml(h.date.slice(5))} · ${escHtml(h.name)} (${Number(h.trips || 0).toLocaleString()}t${escHtml(vsStr)})</option>`;
                }).join('')}
            </select>
        ` : '';

        return `
            <div class="sched-toolbar">
                <div class="sched-nav-group">
                    <div class="sched-view-tabs">
                        <button class="sched-view-tab ${uiState.view === 'year' ? 'active' : ''}" data-set-view="year">Year</button>
                        <button class="sched-view-tab ${uiState.view === 'month' ? 'active' : ''}" data-set-view="month">Month</button>
                        <button class="sched-view-tab ${uiState.view === 'day' ? 'active' : ''}" data-set-view="day">Day Timeline</button>
                    </div>
                    ${navHtml}
                    <input type="date" class="sched-date-input"
                           value="${escHtml(curDateVal)}"
                           min="${escHtml(cal.start_date || '')}"
                           max="${escHtml(cal.end_date || '')}"
                           data-jump-picker="1"
                           title="Jump to date timeline" />
                    ${holidaySelectHtml}
                </div>
                <div class="sched-summary-chips">
                    <span class="sched-chip">Span: ${escHtml(cal.start_date)} → ${escHtml(cal.end_date)}</span>
                    <span class="sched-chip">${Number(sm.active_days || 0)} active / ${Number(sm.total_days || 0)} days</span>
                    <span class="sched-chip">Typical Weekday: ${Number(sm.normal_weekday_trips || 0).toLocaleString()} trips</span>
                    <span class="sched-chip">Routes: ${Number(sm.total_routes_scheduled || 0)}</span>
                </div>
            </div>
        `;
    }

    function renderYearView(cal) {
        const daysMap = cal.days || {};
        const holsByDate = cal.holidays_by_date || {};
        const today = todayYmd();
        const year = uiState.year;
        const monthsHtml = [];

        for (let m = 1; m <= 12; m++) {
            const firstDow = new Date(year, m - 1, 1).getDay();
            const daysInMonth = new Date(year, m, 0).getDate();
            let activeDaysInMonth = 0;
            let monthTripsSum = 0;
            const cells = [];

            for (let blank = 0; blank < firstDow; blank++) {
                cells.push('<div></div>');
            }
            for (let d = 1; d <= daysInMonth; d++) {
                const ymd = fmtYmd(year, m, d);
                const info = daysMap[ymd];
                const isToday = ymd === today;
                const hol = (info && info.holiday) || holsByDate[ymd];
                const holDot = hol ? `<span class="sched-hol-dot" title="${escHtml(hol.name)}"></span>` : '';
                if (!info) {
                    cells.push(`<div class="sched-mini-cell out-range ${isToday ? 'is-today' : ''}" ${hol ? `title="${escHtml(hol.name)}"` : ''}>${d}${holDot}</div>`);
                } else {
                    if (info.trips > 0) {
                        activeDaysInMonth++;
                        monthTripsSum += info.trips;
                    }
                    const covCls = ymd === cal.start_date ? 'is-cov-start' : (ymd === cal.end_date ? 'is-cov-end' : '');
                    const excDot = info.exc ? `<span class="sched-exc-mark ${escHtml(info.exc)}"></span>` : '';
                    cells.push(`
                        <div class="sched-mini-cell in-range sched-lvl-${info.level} ${covCls} ${isToday ? 'is-today' : ''}"
                             data-hover-day="${escHtml(ymd)}"
                             data-open-day="${escHtml(ymd)}">
                            ${d}${excDot}${holDot}
                        </div>
                    `);
                }
            }

            const avgTrips = activeDaysInMonth > 0 ? Math.round(monthTripsSum / activeDaysInMonth) : 0;
            monthsHtml.push(`
                <div class="sched-mini-month" data-open-month="${m}">
                    <div class="sched-mini-month-hdr">
                        <span class="sched-mini-month-name">${escHtml(MONTH_SHORT[m - 1])}</span>
                        <span class="sched-mini-month-meta">${activeDaysInMonth > 0 ? `${activeDaysInMonth}d · ~${avgTrips.toLocaleString()}/d` : 'No service'}</span>
                    </div>
                    <div class="sched-mini-dow-row">
                        ${DOW_SHORT.map((dw) => `<div class="sched-mini-dow">${dw}</div>`).join('')}
                    </div>
                    <div class="sched-mini-days-grid">
                        ${cells.join('')}
                    </div>
                </div>
            `);
        }

        return `
            <div class="sched-year-grid">${monthsHtml.join('')}</div>
            ${renderLegend()}
        `;
    }

    function renderMonthView(cal) {
        const daysMap = cal.days || {};
        const holsByDate = cal.holidays_by_date || {};
        const today = todayYmd();
        const year = uiState.year;
        const month = uiState.month;
        const firstDow = new Date(year, month - 1, 1).getDay();
        const daysInMonth = new Date(year, month, 0).getDate();
        const totalCells = Math.ceil((firstDow + daysInMonth) / 7) * 7;
        const cards = [];

        for (let idx = 0; idx < totalCells; idx++) {
            const dayNum = idx - firstDow + 1;
            if (dayNum < 1 || dayNum > daysInMonth) {
                cards.push(`<div class="sched-day-card out-month"></div>`);
                continue;
            }
            const ymd = fmtYmd(year, month, dayNum);
            const info = daysMap[ymd];
            const isToday = ymd === today;
            const numHtml = isToday
                ? `<span class="sched-day-num today-badge">${dayNum}</span>`
                : `<span class="sched-day-num">${dayNum}</span>`;
            const hol = (info && info.holiday) || holsByDate[ymd];

            if (!info) {
                cards.push(`
                    <div class="sched-day-card out-range">
                        <div class="sched-day-top">
                            ${numHtml}
                            ${hol ? '<span class="sched-holiday-star">★</span>' : ''}
                        </div>
                        ${hol ? `<div class="sched-holiday-label" title="${escHtml(hol.name)}">${escHtml(hol.name)}</div>` : ''}
                        <div class="sched-day-bottom"><span class="sched-day-routes-row">Outside feed</span></div>
                    </div>
                `);
                continue;
            }

            const covCls = ymd === cal.start_date ? 'is-cov-start' : (ymd === cal.end_date ? 'is-cov-end' : '');
            const excPill = info.exc
                ? `<span class="sched-day-exc-pill">${info.exc === 'added' ? '+Exc' : (info.exc === 'removed' ? '-Exc' : '±Exc')}</span>`
                : '';
            const holStar = hol ? `<span class="sched-holiday-star" title="${escHtml(hol.name)}">★</span>` : '';
            const deltaBadge = Math.abs(info.vs_pct || 0) >= 10 && info.typical > 0
                ? `<span class="sched-delta-pill ${info.vs_pct > 0 ? 'pos' : ''}">${info.vs_pct > 0 ? '+' : ''}${info.vs_pct}%</span>`
                : '';

            cards.push(`
                <div class="sched-day-card in-range sched-lvl-${info.level} ${covCls}"
                     data-hover-day="${escHtml(ymd)}"
                     data-open-day="${escHtml(ymd)}">
                    <div>
                        <div class="sched-day-top">
                            ${numHtml}
                            <div style="display:flex;align-items:center;gap:4px;">${excPill}${holStar}</div>
                        </div>
                        ${hol ? `<div class="sched-holiday-label" title="${escHtml(hol.name)}">${escHtml(hol.name)}</div>` : ''}
                    </div>
                    <div class="sched-day-bottom">
                        <div class="sched-day-trips">${Number(info.trips || 0).toLocaleString()} trips</div>
                        <div class="sched-day-routes-row">
                            <span>${Number(info.routes || 0)} routes</span>
                            ${deltaBadge}
                        </div>
                    </div>
                </div>
            `);
        }

        return `
            <div>
                <div class="sched-month-dow-hdr">
                    ${DOW_HEADER.map((d) => `<div>${d}</div>`).join('')}
                </div>
                <div class="sched-month-grid">${cards.join('')}</div>
            </div>
            ${renderLegend()}
        `;
    }

    function renderDayView(cal, dayData) {
        if (!dayData) {
            return `<div class="sched-loading">Loading route trip timeline for ${escHtml(uiState.date)}...</div>`;
        }
        const summary = dayData.routes_summary || [];
        const selectedSet = new Set(dayData.selected_routes || []);
        const totalTrips = Number(dayData.total_trips || 0);
        const totalRoutes = Number(dayData.total_routes || 0);
        const autoExpanded = Boolean(dayData.auto_expanded);

        // Route Picker & Timeline Controls
        const q = (uiState.routeSearch || '').trim().toLowerCase();
        const filteredRoutes = q
            ? summary.filter((r) => (r.label || '').toLowerCase().includes(q) || (r.route_id || '').toLowerCase().includes(q))
            : summary;

        const routeChipsHtml = filteredRoutes.slice(0, 60).map((r) => {
            const sel = selectedSet.has(r.route_id);
            const c = uiState.useRouteColors ? r.color : '#2563EB';
            return `
                <button class="sched-route-chip ${sel ? 'selected' : ''}" data-toggle-route="${escHtml(r.route_id)}">
                    <span class="sched-route-dot" style="background:${escHtml(c)};"></span>
                    <span>${escHtml(r.short_name)}</span>
                    <span style="opacity:0.65;">(${r.trip_count})</span>
                </button>
            `;
        }).join('');

        const scaleHint = !autoExpanded
            ? `<span class="sched-chip" style="border-color:rgba(245,158,11,0.5);">Large feed (${totalTrips.toLocaleString()} trips / ${totalRoutes} routes): showing ${selectedSet.size} selected routes (max 20)</span>`
            : `<span class="sched-chip">${totalTrips.toLocaleString()} trips across ${totalRoutes} routes</span>`;

        const activeSids = dayData.active_services || [];
        const dayHol = dayData.holiday || (dayData.day_info && dayData.day_info.holiday);
        const dayInfoObj = dayData.day_info || {};
        const vsBadge = dayInfoObj.typical > 0
            ? `<span class="sched-chip">${dayInfoObj.vs_pct > 0 ? '+' : ''}${dayInfoObj.vs_pct || 0}% vs typical day</span>`
            : '';

        const svcStripHtml = (dayHol || activeSids.length > 0) ? `
            <div class="sched-svc-strip">
                ${dayHol ? `<span class="sched-holiday-pill">★ ${escHtml(dayHol.name)}</span>` : ''}
                ${vsBadge}
                <span style="font-weight:700;color:var(--app-muted);margin-left:2px;">Active service_ids (${activeSids.length}):</span>
                ${activeSids.slice(0, 6).map((sid) => `<span class="sched-svc-pill">${escHtml(sid)}</span>`).join('')}
                ${activeSids.length > 6 ? `<span class="sched-chip">+${activeSids.length - 6} more</span>` : ''}
            </div>
        ` : '';

        const pausedRoutes = dayData.paused_routes || [];
        const pausedHtml = pausedRoutes.length > 0 ? `
            <div class="sched-paused-bar">
                <div class="sched-paused-hdr">
                    <span>⏸ ${pausedRoutes.length} route${pausedRoutes.length === 1 ? '' : 's'} not running on this day (${pausedRoutes.slice(0, 4).map((r) => escHtml(r.short_name)).join(', ')}${pausedRoutes.length > 4 ? `, +${pausedRoutes.length - 4} more` : ''})</span>
                    <button class="sched-btn" data-toggle-paused="1">${uiState.pausedExpanded ? 'Hide Paused' : 'Show Paused'}</button>
                </div>
                ${uiState.pausedExpanded ? `
                    <div class="sched-paused-list">
                        ${pausedRoutes.map((r) => `
                            <span class="sched-paused-chip" title="${escHtml(r.label)}">
                                <span class="sched-route-dot" style="background:${escHtml(r.color)};opacity:0.5;"></span>
                                ${escHtml(r.short_name)}
                            </span>
                        `).join('')}
                    </div>
                ` : ''}
            </div>
        ` : '';

        const pickerHtml = summary.length > 0 ? `
            <div class="sched-route-picker">
                <div class="sched-route-picker-top">
                    <div class="sched-nav-group">
                        <input type="search" class="sched-route-search" placeholder="Filter routes (${summary.length})..."
                               value="${escHtml(uiState.routeSearch)}" data-route-search="1" />
                        ${scaleHint}
                    </div>
                    <div class="sched-nav-group">
                        <span style="font-size:11.5px;color:var(--app-muted);font-weight:600;">Zoom:</span>
                        ${['fit', '1x', '2x', '3x'].map((z) =>
                            `<button class="sched-btn ${uiState.zoom === z ? 'active' : ''}" data-zoom="${z}">${z === 'fit' ? 'Fit' : z}</button>`
                        ).join('')}
                        <button class="sched-btn ${uiState.useRouteColors ? 'active' : ''}" data-toggle-colors="1">
                            Route Colors: ${uiState.useRouteColors ? 'On' : 'Off'}
                        </button>
                    </div>
                </div>
                <div class="sched-route-chips">
                    ${routeChipsHtml || '<span style="font-size:11px;color:var(--app-muted);">No routes match filter.</span>'}
                </div>
            </div>
        ` : '';

        const groups = dayData.groups || [];
        if (groups.length === 0) {
            return `
                ${svcStripHtml}
                ${pausedHtml}
                ${pickerHtml}
                <div class="sched-empty-state">
                    No scheduled trips operate on <strong>${escHtml(uiState.date)}</strong>.
                </div>
            `;
        }

        const minSec = Number(dayData.min_sec || 0);
        const maxSec = Math.max(86400, Number(dayData.max_sec || 86400));
        const spanSec = Math.max(3600, maxSec - minSec);
        const totalHours = Math.max(1, Math.round(spanSec / 3600));

        const zoomWidths = { 'fit': '100%', '1x': '1250px', '2x': '2300px', '3x': '3500px' };
        const axisWidthStyle = uiState.zoom === 'fit'
            ? 'min-width:100%;'
            : `min-width:${zoomWidths[uiState.zoom] || '1250px'};`;

        const ticks = [];
        for (let h = 0; h < totalHours; h++) {
            const pct = (h / totalHours) * 100;
            ticks.push(`<div class="sched-hour-tick" style="left:${pct.toFixed(4)}%;">${escHtml(formatHourTick(h))}</div>`);
        }

        // Index trips by id for fast hover lookup without large inline JSON attributes
        window._gtfsScheduleTripLookup = {};

        const rowsHtml = groups.map((rg) => {
            const barColor = uiState.useRouteColors ? rg.color : '#2563EB';
            const subHtml = (rg.subgroups || []).map((sg, sIdx) => {
                const lanes = Math.max(1, Number(sg.lanes || 1));
                const trackHeight = Math.max(38, lanes * 22 + 12);
                const barsHtml = (sg.trips || []).map((tr) => {
                    const uid = `${rg.route_id}::${tr.trip_id}`;
                    window._gtfsScheduleTripLookup[uid] = {
                        route_label: rg.label,
                        trip_id: tr.trip_id,
                        headsign: tr.headsign,
                        service_id: tr.service_id,
                        start_str: tr.start_str,
                        end_str: tr.end_str,
                        dur_min: tr.dur_min,
                        stop_count: tr.stop_count,
                        prev_gap_min: tr.prev_gap_min,
                    };
                    const leftPct = Math.max(0, ((tr.start_sec - minSec) / spanSec) * 100);
                    const widthPct = Math.max(0.45, ((Math.max(tr.end_sec, tr.start_sec + 180) - tr.start_sec) / spanSec) * 100);
                    const topPx = 6 + Number(tr.lane || 0) * 22;
                    const tripColor = uiState.useRouteColors
                        ? barColor
                        : (sIdx % 2 === 0 ? '#2563EB' : '#6366F1');
                    const txtColor = contrastText(tripColor);
                    const barLabel = tr.headsign || tr.trip_id;
                    return `
                        <div class="sched-trip-bar"
                             data-trip-uid="${escHtml(uid)}"
                             style="left:${leftPct.toFixed(4)}%;width:${widthPct.toFixed(4)}%;top:${topPx}px;background:${escHtml(tripColor)};color:${txtColor};">
                            ${escHtml(barLabel)}
                        </div>
                    `;
                }).join('');

                const tripWord = Number(sg.trip_count) === 1 ? 'trip' : 'trips';
                return `
                    <div class="sched-subgroup-row ${sIdx === 0 ? 'first-sub' : ''}">
                        <div class="sched-row-label" style="min-height:${trackHeight}px;">
                            <div class="sched-row-sub">
                                <span title="${escHtml(sg.label)}">${escHtml(sg.label)}</span>
                                <span class="sched-count-pill">${sg.trip_count} ${tripWord}</span>
                            </div>
                        </div>
                        <div class="sched-row-track" style="height:${trackHeight}px;--sched-hours:${totalHours};">
                            ${barsHtml}
                        </div>
                    </div>
                `;
            }).join('');

            const dirCount = (rg.subgroups || []).length;
            const spanHtml = rg.first_str && rg.last_str
                ? `<span class="sched-span-meta">Span: ${escHtml(rg.first_str)}–${escHtml(rg.last_str)}</span>`
                : '';
            const routeHdrHtml = `
                <div class="sched-route-hdr-row">
                    <div class="sched-route-hdr-label">
                        <div class="sched-row-title">
                            <span class="sched-row-name">
                                <span class="sched-route-dot" style="background:${escHtml(barColor)};"></span>
                                <span title="${escHtml(rg.label)}">${escHtml(rg.label)}</span>
                            </span>
                            <span class="sched-count-pill total">${rg.trip_count} total</span>
                        </div>
                    </div>
                    <div class="sched-route-hdr-track">
                        ${spanHtml}
                        <span class="sched-span-meta">· ${dirCount} ${dirCount === 1 ? 'direction' : 'directions'}</span>
                    </div>
                </div>
            `;

            return `<div class="sched-route-block">${routeHdrHtml}${subHtml}</div>`;
        }).join('');

        return `
            ${svcStripHtml}
            ${pausedHtml}
            ${pickerHtml}
            <div class="sched-gantt-outer">
                <div class="sched-gantt-inner" style="${axisWidthStyle}">
                    <div class="sched-gantt-header">
                        <div class="sched-gantt-corner">
                            <span>ROUTE / DIRECTION</span>
                            <span>TRIPS</span>
                        </div>
                        <div class="sched-gantt-axis">
                            ${ticks.join('')}
                        </div>
                    </div>
                    ${rowsHtml}
                </div>
            </div>
        `;
    }

    function render() {
        const root = document.getElementById('gtfs-schedule-root');
        if (!root) return;
        hidePopover();

        const cal = uiState.calData;
        if (!cal) {
            root.innerHTML = `<div class="sched-loading">Loading schedule calendar...</div>`;
            return;
        }
        if (!cal.has_schedule) {
            root.innerHTML = `<div class="sched-empty-state">${escHtml(cal.reason || 'This feed has no valid calendar.txt or calendar_dates.txt service data.')}</div>`;
            return;
        }

        let bodyHtml = '';
        if (uiState.view === 'year') {
            bodyHtml = renderYearView(cal);
        } else if (uiState.view === 'month') {
            bodyHtml = renderMonthView(cal);
        } else {
            bodyHtml = renderDayView(cal, uiState.dayData);
        }

        root.innerHTML = `
            ${renderToolbar(cal)}
            ${renderQaBanner(cal)}
            ${bodyHtml}
        `;

        bindDomEvents(root);
    }

    async function loadDay(dateStr) {
        uiState.date = dateStr;
        uiState.view = 'day';
        uiState.dayData = null;
        render();

        if (window._gtfsDayAbort) {
            window._gtfsDayAbort.abort();
        }
        const ac = new AbortController();
        window._gtfsDayAbort = ac;

        const qs = new URLSearchParams({ date: dateStr });
        if (uiState.selectedRoutes && uiState.selectedRoutes.length > 0) {
            qs.set('routes', uiState.selectedRoutes.join(','));
        }
        const url = `/api/schedule/${encodeURIComponent(uiState.sessionId)}/${encodeURIComponent(uiState.prefix)}/day?${qs.toString()}`;
        try {
            const resp = await fetch(url, { signal: ac.signal });
            if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
            const data = await resp.json();
            if (ac.signal.aborted) return;
            uiState.dayData = data;
            if (!uiState.selectedRoutes && Array.isArray(data.selected_routes)) {
                uiState.selectedRoutes = [...data.selected_routes];
            }
            render();
        } catch (err) {
            if (err && err.name === 'AbortError') return;
            const root = document.getElementById('gtfs-schedule-root');
            if (root) {
                root.innerHTML = `<div class="sched-empty-state">Failed to load day timeline: ${escHtml(err.message || err)}</div>`;
            }
        }
    }

    function shiftMonth(delta) {
        let m = uiState.month + delta;
        let y = uiState.year;
        if (m < 1) { m = 12; y--; }
        if (m > 12) { m = 1; y++; }
        uiState.year = y;
        uiState.month = m;
        render();
    }

    function shiftDay(delta) {
        if (!uiState.date) return;
        const dt = new Date(uiState.date + 'T12:00:00');
        dt.setDate(dt.getDate() + delta);
        const nextYmd = fmtYmd(dt.getFullYear(), dt.getMonth() + 1, dt.getDate());
        uiState.year = dt.getFullYear();
        uiState.month = dt.getMonth() + 1;
        loadDay(nextYmd);
    }

    function bindDomEvents(root) {
        root.querySelectorAll('[data-set-view]').forEach((btn) => {
            btn.addEventListener('click', () => {
                const v = btn.getAttribute('data-set-view');
                if (v === 'day') {
                    const targetDate = uiState.date || (uiState.calData && uiState.calData.default_date);
                    if (targetDate) loadDay(targetDate);
                } else {
                    uiState.view = v;
                    render();
                }
            });
        });

        root.querySelectorAll('[data-nav]').forEach((btn) => {
            btn.addEventListener('click', () => {
                const nav = btn.getAttribute('data-nav');
                const years = (uiState.calData && uiState.calData.years) || [];
                const idx = years.indexOf(uiState.year);
                if (nav === 'prev-year' && idx > 0) {
                    uiState.year = years[idx - 1];
                    render();
                } else if (nav === 'next-year' && idx >= 0 && idx < years.length - 1) {
                    uiState.year = years[idx + 1];
                    render();
                } else if (nav === 'to-year') {
                    uiState.view = 'year';
                    render();
                } else if (nav === 'prev-month') {
                    shiftMonth(-1);
                } else if (nav === 'next-month') {
                    shiftMonth(1);
                } else if (nav === 'to-month') {
                    if (uiState.date) {
                        uiState.year = parseInt(uiState.date.slice(0, 4), 10);
                        uiState.month = parseInt(uiState.date.slice(5, 7), 10);
                    }
                    uiState.view = 'month';
                    render();
                } else if (nav === 'prev-day') {
                    shiftDay(-1);
                } else if (nav === 'next-day') {
                    shiftDay(1);
                }
            });
        });

        const qaToggle = root.querySelector('[data-toggle-qa]');
        if (qaToggle) {
            qaToggle.addEventListener('click', () => {
                uiState.qaExpanded = !uiState.qaExpanded;
                render();
            });
        }

        const pausedToggle = root.querySelector('[data-toggle-paused]');
        if (pausedToggle) {
            pausedToggle.addEventListener('click', () => {
                uiState.pausedExpanded = !uiState.pausedExpanded;
                render();
            });
        }

        const jumpPicker = root.querySelector('[data-jump-picker]');
        if (jumpPicker) {
            jumpPicker.addEventListener('change', () => {
                const d = jumpPicker.value;
                if (d) {
                    uiState.year = parseInt(d.slice(0, 4), 10);
                    uiState.month = parseInt(d.slice(5, 7), 10);
                    uiState.selectedRoutes = null;
                    loadDay(d);
                }
            });
        }

        const holSelect = root.querySelector('[data-holiday-select]');
        if (holSelect) {
            holSelect.addEventListener('change', () => {
                const d = holSelect.value;
                if (d) {
                    uiState.year = parseInt(d.slice(0, 4), 10);
                    uiState.month = parseInt(d.slice(5, 7), 10);
                    uiState.selectedRoutes = null;
                    loadDay(d);
                }
            });
        }

        root.querySelectorAll('[data-jump-date]').forEach((chip) => {
            chip.addEventListener('click', () => {
                const d = chip.getAttribute('data-jump-date');
                if (d) {
                    uiState.year = parseInt(d.slice(0, 4), 10);
                    uiState.month = parseInt(d.slice(5, 7), 10);
                    uiState.selectedRoutes = null;
                    loadDay(d);
                }
            });
        });

        root.querySelectorAll('[data-open-month]').forEach((card) => {
            card.addEventListener('click', (ev) => {
                if (ev.target.closest('[data-open-day]')) return;
                const m = parseInt(card.getAttribute('data-open-month'), 10);
                if (m >= 1 && m <= 12) {
                    uiState.month = m;
                    uiState.view = 'month';
                    render();
                }
            });
        });

        root.querySelectorAll('[data-open-day]').forEach((cell) => {
            cell.addEventListener('click', (ev) => {
                ev.stopPropagation();
                const d = cell.getAttribute('data-open-day');
                if (d) {
                    uiState.year = parseInt(d.slice(0, 4), 10);
                    uiState.month = parseInt(d.slice(5, 7), 10);
                    uiState.selectedRoutes = null;
                    loadDay(d);
                }
            });
        });

        root.querySelectorAll('[data-hover-day]').forEach((cell) => {
            cell.addEventListener('mouseenter', (ev) => {
                const d = cell.getAttribute('data-hover-day');
                const info = uiState.calData && uiState.calData.days && uiState.calData.days[d];
                if (info) showPopover(ev, buildDayPopoverHtml(d, info));
            });
            cell.addEventListener('mousemove', movePopover);
            cell.addEventListener('mouseleave', hidePopover);
        });

        root.querySelectorAll('[data-zoom]').forEach((btn) => {
            btn.addEventListener('click', () => {
                uiState.zoom = btn.getAttribute('data-zoom') || 'fit';
                render();
            });
        });

        const colorBtn = root.querySelector('[data-toggle-colors]');
        if (colorBtn) {
            colorBtn.addEventListener('click', () => {
                uiState.useRouteColors = !uiState.useRouteColors;
                render();
            });
        }

        const searchEl = root.querySelector('[data-route-search]');
        if (searchEl) {
            searchEl.addEventListener('input', (ev) => {
                const caret = ev.target.selectionStart || 0;
                uiState.routeSearch = ev.target.value || '';
                render();
                const nextInput = document.querySelector('[data-route-search]');
                if (nextInput) {
                    nextInput.focus();
                    nextInput.setSelectionRange(caret, caret);
                }
            });
        }

        root.querySelectorAll('[data-toggle-route]').forEach((btn) => {
            btn.addEventListener('click', () => {
                const rid = btn.getAttribute('data-toggle-route');
                if (!rid) return;
                const cur = new Set(uiState.selectedRoutes || (uiState.dayData && uiState.dayData.selected_routes) || []);
                if (cur.has(rid)) {
                    if (cur.size > 1) cur.delete(rid);
                } else {
                    if (cur.size >= 20) {
                        const first = cur.values().next().value;
                        cur.delete(first);
                    }
                    cur.add(rid);
                }
                uiState.selectedRoutes = Array.from(cur);
                loadDay(uiState.date);
            });
        });

        root.querySelectorAll('[data-trip-uid]').forEach((bar) => {
            bar.addEventListener('mouseenter', (ev) => {
                const uid = bar.getAttribute('data-trip-uid');
                const tr = window._gtfsScheduleTripLookup && window._gtfsScheduleTripLookup[uid];
                if (!tr) return;
                const html = `
                    <div class="sched-pop-title">${escHtml(tr.route_label)}</div>
                    <div class="sched-pop-grid">
                        <div class="sched-pop-muted">Trip ID</div><div style="font-weight:700;">${escHtml(tr.trip_id)}</div>
                        ${tr.headsign ? `<div class="sched-pop-muted">Headsign</div><div>${escHtml(tr.headsign)}</div>` : ''}
                        <div class="sched-pop-muted">Time</div><div style="font-weight:700;">${escHtml(tr.start_str)} – ${escHtml(tr.end_str)}</div>
                        <div class="sched-pop-muted">Duration</div><div>${tr.dur_min} min</div>
                        ${tr.prev_gap_min != null ? `<div class="sched-pop-muted">Headway</div><div>${tr.prev_gap_min} min after prev</div>` : ''}
                        <div class="sched-pop-muted">Stops</div><div>${tr.stop_count}</div>
                        <div class="sched-pop-muted">Service ID</div><div>${escHtml(tr.service_id)}</div>
                    </div>
                `;
                showPopover(ev, html);
            });
            bar.addEventListener('mousemove', movePopover);
            bar.addEventListener('mouseleave', hidePopover);
        });
    }

    window.loadGtfsSchedule = async function (sessionId, prefix, version) {
        uiState.sessionId = sessionId;
        uiState.prefix = prefix;
        uiState.version = version;
        uiState.dayData = null;
        uiState.selectedRoutes = null;
        uiState.routeSearch = '';

        const cacheKey = `${sessionId}:${prefix}:${version}`;
        if (window._gtfsScheduleCache[cacheKey]) {
            const cal = window._gtfsScheduleCache[cacheKey];
            uiState.calData = cal;
            uiState.view = 'year';
            uiState.year = cal.default_year || new Date().getFullYear();
            uiState.month = cal.default_month || 1;
            uiState.date = cal.default_date || null;
            render();
            return;
        }

        uiState.calData = null;
        render();

        if (window._gtfsScheduleAbort) {
            window._gtfsScheduleAbort.abort();
        }
        const ac = new AbortController();
        window._gtfsScheduleAbort = ac;

        const url = `/api/schedule/${encodeURIComponent(sessionId)}/${encodeURIComponent(prefix)}/calendar?v=${encodeURIComponent(version)}`;
        try {
            const resp = await fetch(url, { signal: ac.signal });
            if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
            const cal = await resp.json();
            if (ac.signal.aborted) return;
            window._gtfsScheduleCache[cacheKey] = cal;
            uiState.calData = cal;
            uiState.view = 'year';
            uiState.year = cal.default_year || new Date().getFullYear();
            uiState.month = cal.default_month || 1;
            uiState.date = cal.default_date || null;
            render();
        } catch (err) {
            if (err && err.name === 'AbortError') return;
            const root = document.getElementById('gtfs-schedule-root');
            if (root) {
                root.innerHTML = `<div class="sched-empty-state">Failed to load service calendar: ${escHtml(err.message || err)}</div>`;
            }
        }
    };
})();
