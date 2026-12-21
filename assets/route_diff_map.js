const RDIFF_STYLE_LIGHT = 'https://basemaps.cartocdn.com/gl/positron-gl-style/style.json';
const RDIFF_STYLE_DARK = 'https://basemaps.cartocdn.com/gl/dark-matter-gl-style/style.json';

window._gtfsRouteDiffDeck = null;
window._gtfsRouteDiffPayload = null;
window._gtfsRouteDiffOpts = { hide_unchanged: false, show_rail_ref: false };
window._gtfsRouteDiffState = {
    filter: 'changed',
    search: '',
    soloKey: null,
    soloLabel: '',
    hoverKey: null,
    hoverSource: null,
};
window._gtfsRouteDiffSyncSeq = 0;
window._gtfsRouteDiffAbort = null;
window._gtfsRouteDiffDark = false;
window._gtfsRouteDiffSplitCache = null;

window._escRdHtml = function(str) {
    return String(str ?? '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
};

window._getRouteDiffSegmented = function(payload) {
    const cache = window._gtfsRouteDiffSplitCache;
    if (cache && cache.payload === payload) return cache;
    const unchanged = [];
    const removed = [];
    const added = [];
    for (const seg of (payload?.segments || [])) {
        if (seg.st === 'added') added.push(seg);
        else if (seg.st === 'removed') removed.push(seg);
        else unchanged.push(seg);
    }
    const next = { payload, unchanged, removed, added };
    window._gtfsRouteDiffSplitCache = next;
    return next;
};

window._zoomRouteDiffBbox = function(bbox) {
    if (!bbox || bbox.length < 4 || !window._gtfsRouteDiffDeck) return;
    const [minLon, minLat, maxLon, maxLat] = bbox;
    const centerLon = (minLon + maxLon) / 2;
    const centerLat = (minLat + maxLat) / 2;
    const container = document.getElementById('gtfs-rdiff-map-container');
    const w = (container && container.clientWidth) ? container.clientWidth : 800;
    const h = (container && container.clientHeight) ? container.clientHeight : 600;
    const latRad = (lat) => {
        const sin = Math.sin((Math.max(-85, Math.min(85, lat)) * Math.PI) / 180);
        return Math.log((1 + sin) / (1 - sin)) / 2;
    };
    const lonFrac = Math.abs(maxLon - minLon) / 360;
    const latFrac = Math.abs(latRad(maxLat) - latRad(minLat)) / (2 * Math.PI);
    const pad = 0.78;
    let zoom = 13.5;
    if (lonFrac > 1e-6 || latFrac > 1e-6) {
        const zLon = lonFrac > 1e-6 ? Math.log2((w * pad) / (512 * lonFrac)) : 16;
        const zLat = latFrac > 1e-6 ? Math.log2((h * pad) / (512 * latFrac)) : 16;
        zoom = Math.max(4, Math.min(16, Math.min(zLon, zLat)));
    }
    window._gtfsRouteDiffDeck.setProps({
        initialViewState: {
            longitude: centerLon,
            latitude: centerLat,
            zoom: zoom,
            pitch: 0,
            transitionDuration: 420,
            _ts: Date.now(),
        },
    });
};

window.recenterRouteDiffMap = function() {
    const payload = window._gtfsRouteDiffPayload;
    const deckInst = window._gtfsRouteDiffDeck;
    if (!payload || !deckInst) return;
    const st = window._gtfsRouteDiffState;
    if (st.soloKey) {
        const route = (payload.routes || []).find(r => r.key === st.soloKey);
        if (route && route.bbox) {
            window._zoomRouteDiffBbox(route.bbox);
            return;
        }
    }
    let minLon = Infinity, minLat = Infinity, maxLon = -Infinity, maxLat = -Infinity;
    let found = false;
    for (const r of (payload.routes || [])) {
        if (!r.bbox) continue;
        found = true;
        minLon = Math.min(minLon, r.bbox[0]);
        minLat = Math.min(minLat, r.bbox[1]);
        maxLon = Math.max(maxLon, r.bbox[2]);
        maxLat = Math.max(maxLat, r.bbox[3]);
    }
    if (found) {
        window._zoomRouteDiffBbox([minLon, minLat, maxLon, maxLat]);
    } else {
        deckInst.setProps({
            initialViewState: {
                longitude: payload.center_lon ?? -118.2437,
                latitude: payload.center_lat ?? 34.0522,
                zoom: payload.zoom ?? 10,
                pitch: 0,
                transitionDuration: 400,
                _ts: Date.now(),
            },
        });
    }
};

window.toggleRouteDiffSidebar = function(forceOpen) {
    const sb = document.getElementById('gtfs-rdiff-sidebar');
    if (!sb) return;
    const next = typeof forceOpen === 'boolean' ? forceOpen : sb.classList.contains('gtfs-rd-collapsed');
    sb.classList.toggle('gtfs-rd-collapsed', !next);
    window.resizeRouteDiffMap();
};

window.resizeRouteDiffMap = function() {
    requestAnimationFrame(() => {
        try { window.dispatchEvent(new Event('resize')); } catch (e) {}
        try { window._gtfsRouteDiffDeck?.getMapboxMap?.()?.resize?.(); } catch (e) {}
        try { window._gtfsRouteDiffDeck?.redraw?.(true); } catch (e) {}
    });
};

window._syncRouteDiffHoverDom = function() {
    const sb = document.getElementById('gtfs-rdiff-sidebar');
    if (!sb) return;
    sb.querySelectorAll('.gtfs-rd-hover').forEach(el => el.classList.remove('gtfs-rd-hover'));
    const st = window._gtfsRouteDiffState;
    if (st.hoverKey && st.hoverSource === 'map') {
        const row = sb.querySelector('[data-rd-route="' + CSS.escape(st.hoverKey) + '"]');
        if (row) row.classList.add('gtfs-rd-hover');
    }
};

window._setRouteDiffHover = function(routeKey, source) {
    const st = window._gtfsRouteDiffState;
    if (!routeKey) {
        if (!st.hoverKey) return;
        if (source && st.hoverSource !== source) return;
        st.hoverKey = null;
        st.hoverSource = null;
        window._syncRouteDiffHoverDom();
        window._renderRouteDiffDeck(false);
        return;
    }
    if (st.hoverKey === routeKey && st.hoverSource === source) return;
    st.hoverKey = routeKey;
    st.hoverSource = source;
    window._syncRouteDiffHoverDom();
    window._renderRouteDiffDeck(false);
};

window._ensureRouteDiffListeners = function(sb) {
    if (!sb || sb.dataset.rdBound === '1') return;
    sb.dataset.rdBound = '1';

    sb.addEventListener('input', (e) => {
        if (e.target && e.target.matches('[data-rd-search]')) {
            window._gtfsRouteDiffState.search = e.target.value || '';
            window._renderRouteDiffSidebar();
        }
    });

    sb.addEventListener('click', (e) => {
        const fBtn = e.target.closest('[data-rd-filter]');
        if (fBtn) {
            window._gtfsRouteDiffState.filter = fBtn.dataset.rdFilter;
            window._renderRouteDiffSidebar();
            return;
        }
        const actionEl = e.target.closest('[data-rd-action]');
        if (actionEl && actionEl.dataset.rdAction === 'clear-solo') {
            window._gtfsRouteDiffState.soloKey = null;
            window._gtfsRouteDiffState.soloLabel = '';
            window._renderRouteDiffSidebar();
            window._renderRouteDiffDeck(false);
            return;
        }
        const row = e.target.closest('[data-rd-route]');
        if (row) {
            const rk = row.dataset.rdRoute;
            const st = window._gtfsRouteDiffState;
            if (st.soloKey === rk) {
                st.soloKey = null;
                st.soloLabel = '';
            } else {
                const route = (window._gtfsRouteDiffPayload?.routes || []).find(r => r.key === rk);
                st.soloKey = rk;
                st.soloLabel = route ? route.label : rk;
                if (route && route.bbox) window._zoomRouteDiffBbox(route.bbox);
            }
            window._renderRouteDiffSidebar();
            window._renderRouteDiffDeck(false);
        }
    });

    sb.addEventListener('pointerover', (e) => {
        const row = e.target.closest('[data-rd-route]');
        if (!row) {
            window._setRouteDiffHover(null, 'list');
            return;
        }
        window._setRouteDiffHover(row.dataset.rdRoute, 'list');
    });

    sb.addEventListener('pointerleave', () => {
        window._setRouteDiffHover(null, 'list');
    });
};

window._renderRouteDiffSidebar = function() {
    const sb = document.getElementById('gtfs-rdiff-sidebar');
    if (!sb) return;
    window._ensureRouteDiffListeners(sb);

    const summaryEl = sb.querySelector('[data-rd-summary]');
    const filtersEl = sb.querySelector('[data-rd-filters]');
    const searchEl = sb.querySelector('[data-rd-search]');
    const soloEl = sb.querySelector('[data-rd-solo]');
    const listEl = sb.querySelector('[data-rd-list]');
    if (!listEl) return;

    const payload = window._gtfsRouteDiffPayload;
    const routes = payload?.routes || [];
    const summary = payload?.summary || {};
    const st = window._gtfsRouteDiffState;

    if (summaryEl) {
        if (summary.compare_mode === 'whole_network') {
            summaryEl.innerHTML =
                '<span class="gtfs-rd-chip">Whole Network</span>' +
                '<span class="gtfs-rd-chip added">+' + (summary.total_added_km || 0) + ' km</span>' +
                '<span class="gtfs-rd-chip removed">-' + (summary.total_removed_km || 0) + ' km</span>';
        } else {
            summaryEl.innerHTML =
                '<span class="gtfs-rd-chip modified">' + (summary.modified_routes || 0) + ' Modified</span>' +
                '<span class="gtfs-rd-chip added">+' + (summary.added_routes || 0) + ' Routes</span>' +
                '<span class="gtfs-rd-chip removed">-' + (summary.removed_routes || 0) + ' Routes</span>' +
                '<span class="gtfs-rd-chip">' + (summary.unchanged_routes || 0) + ' Same</span>' +
                '<span class="gtfs-rd-chip added">+' + (summary.total_added_km || 0) + ' km</span>' +
                '<span class="gtfs-rd-chip removed">-' + (summary.total_removed_km || 0) + ' km</span>';
        }
    }

    if (filtersEl) {
        const changedCount = (summary.modified_routes || 0) + (summary.added_routes || 0) + (summary.removed_routes || 0);
        const btns = [
            ['changed', 'Changed (' + changedCount + ')'],
            ['all', 'All (' + routes.length + ')'],
            ['modified', 'Modified'],
            ['added_route', 'Added'],
            ['removed_route', 'Removed'],
        ];
        filtersEl.innerHTML = btns.map(([key, txt]) =>
            '<button type="button" class="gtfs-rd-fbtn ' + (st.filter === key ? 'active' : '') + '" data-rd-filter="' + key + '">' + txt + '</button>'
        ).join('');
    }

    if (searchEl && searchEl.value !== st.search) {
        searchEl.value = st.search;
    }

    if (soloEl) {
        if (st.soloKey) {
            soloEl.style.display = 'flex';
            soloEl.innerHTML =
                '<span class="gtfs-lp-solo-label">Solo: ' + window._escRdHtml(st.soloLabel) + '</span>' +
                '<button type="button" class="gtfs-lp-btn" data-rd-action="clear-solo">Show All</button>';
        } else {
            soloEl.style.display = 'none';
            soloEl.innerHTML = '';
        }
    }

    const q = (st.search || '').trim().toLowerCase();
    const filtered = routes.filter(r => {
        if (st.filter === 'changed' && r.status === 'unchanged') return false;
        if (st.filter === 'modified' && r.status !== 'modified') return false;
        if (st.filter === 'added_route' && r.status !== 'added_route') return false;
        if (st.filter === 'removed_route' && r.status !== 'removed_route') return false;
        if (q && !(r.label || '').toLowerCase().includes(q) && !(r.short_name || '').toLowerCase().includes(q)) {
            return false;
        }
        return true;
    });

    if (filtered.length === 0) {
        listEl.innerHTML = '<div class="gtfs-lp-empty">No matching routes for this filter.</div>';
        return;
    }

    const badgeLabels = {
        added_route: 'Added',
        removed_route: 'Removed',
        modified: 'Modified',
        unchanged: 'Same',
    };

    listEl.innerHTML = filtered.map(r => {
        const isActive = st.soloKey === r.key;
        const deltas = [];
        if (r.added_km > 0) deltas.push('<span class="gtfs-rd-delta-add">+' + r.added_km + ' km</span>');
        if (r.removed_km > 0) deltas.push('<span class="gtfs-rd-delta-rem">-' + r.removed_km + ' km</span>');
        if (deltas.length === 0) deltas.push('<span>' + (r.unchanged_km || 0) + ' km aligned</span>');

        return (
            '<div class="gtfs-rd-row ' + (isActive ? 'gtfs-rd-active' : '') + '" data-rd-route="' + window._escRdHtml(r.key) + '">' +
                '<div class="gtfs-rd-row-main">' +
                    '<div class="gtfs-rd-title" title="' + window._escRdHtml(r.label) + '">' + window._escRdHtml(r.label) + '</div>' +
                    '<div class="gtfs-rd-meta">' + deltas.join('<span>&bull;</span>') + '</div>' +
                '</div>' +
                '<span class="gtfs-rd-badge ' + r.status + '">' + (badgeLabels[r.status] || r.status) + '</span>' +
            '</div>'
        );
    }).join('');
    window._syncRouteDiffHoverDom();
};

window._renderRouteDiffDeck = function(recenter) {
    const payload = window._gtfsRouteDiffPayload;
    if (!payload) return;
    if (!window.deck || !window.maplibregl) {
        setTimeout(() => window._renderRouteDiffDeck(recenter), 150);
        return;
    }
    const container = document.getElementById('gtfs-rdiff-map-container');
    if (!container) return;

    const isDark = !!(document.body && document.body.classList.contains('body--dark'));
    window._gtfsRouteDiffDark = isDark;
    const st = window._gtfsRouteDiffState;
    const opts = window._gtfsRouteDiffOpts || {};
    const split = window._getRouteDiffSegmented(payload);

    const activeRouteKey = st.soloKey || st.hoverKey || null;
    const focusKey = st.soloKey || st.hoverKey || 'none';
    const baseUnchangedAlpha = activeRouteKey ? 28 : 130;
    const baseDiffAlpha = activeRouteKey ? 40 : 235;

    const layers = [];
    if (opts.show_rail_ref && window._gtfsRailGeojson) {
        layers.push(new deck.GeoJsonLayer({
            id: 'rdiff_rail_ref',
            data: window._gtfsRailGeojson,
            stroked: true,
            filled: false,
            opacity: isDark ? 0.24 : 0.14,
            lineWidthUnits: 'pixels',
            lineWidthMinPixels: 2,
            getLineColor: f => (f.properties && f.properties.line_color) || [100, 100, 100, 220],
            getLineWidth: 3,
            pickable: false,
        }));
    }

    if (!opts.hide_unchanged && split.unchanged.length > 0) {
        layers.push(new deck.PathLayer({
            id: 'rdiff_unchanged',
            data: split.unchanged,
            getPath: d => d.path,
            getColor: d => (activeRouteKey && d.rk === activeRouteKey) ? [148, 163, 184, 210] : [148, 163, 184, baseUnchangedAlpha],
            getWidth: d => (activeRouteKey && d.rk === activeRouteKey) ? 4 : 2,
            widthUnits: 'pixels',
            widthMinPixels: 1.5,
            widthMaxPixels: 6,
            pickable: true,
            autoHighlight: false,
            updateTriggers: { getColor: [focusKey], getWidth: [focusKey] },
        }));
    }

    if (split.removed.length > 0) {
        layers.push(new deck.PathLayer({
            id: 'rdiff_removed',
            data: split.removed,
            getPath: d => d.path,
            getColor: d => (activeRouteKey && d.rk === activeRouteKey) ? [239, 68, 68, 255] : [239, 68, 68, baseDiffAlpha],
            getWidth: d => (activeRouteKey && d.rk === activeRouteKey) ? 6 : 4,
            widthUnits: 'pixels',
            widthMinPixels: 3,
            widthMaxPixels: 9,
            pickable: true,
            autoHighlight: false,
            updateTriggers: { getColor: [focusKey], getWidth: [focusKey] },
        }));
    }

    if (split.added.length > 0) {
        layers.push(new deck.PathLayer({
            id: 'rdiff_added',
            data: split.added,
            getPath: d => d.path,
            getColor: d => (activeRouteKey && d.rk === activeRouteKey) ? [16, 185, 129, 255] : [16, 185, 129, baseDiffAlpha],
            getWidth: d => (activeRouteKey && d.rk === activeRouteKey) ? 6 : 4,
            widthUnits: 'pixels',
            widthMinPixels: 3,
            widthMaxPixels: 9,
            pickable: true,
            autoHighlight: false,
            updateTriggers: { getColor: [focusKey], getWidth: [focusKey] },
        }));
    }

    if (activeRouteKey) {
        const focusData = [];
        for (const s of split.unchanged) {
            if (s.rk === activeRouteKey && !opts.hide_unchanged) focusData.push(s);
        }
        for (const s of split.removed) {
            if (s.rk === activeRouteKey) focusData.push(s);
        }
        for (const s of split.added) {
            if (s.rk === activeRouteKey) focusData.push(s);
        }
        if (focusData.length > 0) {
            layers.push(new deck.PathLayer({
                id: 'rdiff_focus',
                data: focusData,
                getPath: d => d.path,
                getColor: d => d.st === 'added' ? [16, 185, 129, 255] : (d.st === 'removed' ? [239, 68, 68, 255] : [100, 116, 139, 240]),
                getWidth: d => d.st === 'unchanged' ? 4 : 6,
                widthUnits: 'pixels',
                widthMinPixels: 3,
                widthMaxPixels: 9,
                pickable: false,
            }));
        }
    }

    if (st.soloKey) {
        const soloRoute = (payload.routes || []).find(r => r.key === st.soloKey);
        const rawEp = soloRoute?.ep || [];
        if (rawEp.length > 0) {
            const epData = rawEp.map(e => {
                const glyph = e.k === 'se' ? 'S/E' : (e.k === 's' ? 'S' : 'E');
                const role = e.k === 'se' ? 'Start & End Terminal' : (e.k === 's' ? 'Start Point' : 'End Point');
                const feedDesc = e.f === 'B'
                    ? 'New Terminus (Feed B)'
                    : (e.f === 'A' ? 'Old Terminus (Feed A)' : 'Shared Terminus (Feed A & B)');
                const color = e.f === 'B'
                    ? [16, 185, 129, 255]
                    : (e.f === 'A' ? [239, 68, 68, 255] : [99, 102, 241, 255]);
                return {
                    pos: e.pos,
                    k: e.k,
                    f: e.f,
                    glyph,
                    color,
                    tooltip_text:
                        role + ' — ' + feedDesc +
                        '\nRoute: ' + (soloRoute?.label || '') +
                        '\nCoord: ' + e.pos[1].toFixed(5) + ', ' + e.pos[0].toFixed(5),
                };
            });
            layers.push(new deck.ScatterplotLayer({
                id: 'rdiff_endpoints',
                data: epData,
                getPosition: d => d.pos,
                getFillColor: d => d.color,
                getLineColor: [255, 255, 255, 255],
                stroked: true,
                lineWidthUnits: 'pixels',
                getLineWidth: 2,
                lineWidthMinPixels: 2,
                getRadius: 35,
                radiusMinPixels: 8,
                radiusMaxPixels: 11,
                pickable: true,
            }));
            layers.push(new deck.TextLayer({
                id: 'rdiff_endpoints_labels',
                data: epData,
                getPosition: d => d.pos,
                getText: d => d.glyph,
                getColor: [255, 255, 255, 255],
                getSize: d => d.glyph.length > 1 ? 8.5 : 10,
                sizeUnits: 'pixels',
                fontFamily: 'system-ui, -apple-system, sans-serif',
                fontWeight: '700',
                getTextAnchor: 'middle',
                getAlignmentBaseline: 'center',
                pickable: false,
            }));
        }
    }

    if (container.dataset.rdHoverBound !== '1') {
        container.dataset.rdHoverBound = '1';
        container.addEventListener('mouseleave', () => window._setRouteDiffHover(null, 'map'));
        container.addEventListener('pointerleave', () => window._setRouteDiffHover(null, 'map'));
    }

    const viewState = {
        longitude: payload.center_lon ?? -118.2437,
        latitude: payload.center_lat ?? 34.0522,
        zoom: payload.zoom ?? 10,
        pitch: 0,
    };

    if (!window._gtfsRouteDiffDeck) {
        window._gtfsRouteDiffDeck = new deck.DeckGL({
            container: container,
            map: maplibregl,
            mapStyle: isDark ? RDIFF_STYLE_DARK : RDIFF_STYLE_LIGHT,
            initialViewState: viewState,
            controller: true,
            layers: layers,
            getTooltip: ({ object }) => {
                if (!object) return null;
                if (object.tooltip_text) {
                    return {
                        text: object.tooltip_text,
                        style: {
                            backgroundColor: '#1e293b',
                            color: '#f8fafc',
                            fontSize: '12px',
                            borderRadius: '6px',
                            padding: '6px 10px',
                        },
                    };
                }
                if (!object.label) return null;
                const stText = object.st === 'added'
                    ? 'Added in Feed B'
                    : (object.st === 'removed' ? 'Removed from Feed A' : 'Unchanged corridor');
                return {
                    text: 'Route: ' + object.label + '\nStatus: ' + stText + '\nSegment: ' + object.km + ' km',
                    style: {
                        backgroundColor: '#1e293b',
                        color: '#f8fafc',
                        fontSize: '12px',
                        borderRadius: '6px',
                        padding: '6px 10px',
                    },
                };
            },
            onHover: (info, event) => {
                if (event && event.buttons) return;
                if (info && info.object && info.object.rk) {
                    window._setRouteDiffHover(info.object.rk, 'map');
                } else {
                    window._setRouteDiffHover(null, 'map');
                }
            },
            onClick: (info) => {
                const stObj = window._gtfsRouteDiffState;
                if (info && info.object && info.object.rk) {
                    const rk = info.object.rk;
                    if (stObj.soloKey === rk) {
                        stObj.soloKey = null;
                        stObj.soloLabel = '';
                    } else {
                        const route = (window._gtfsRouteDiffPayload?.routes || []).find(r => r.key === rk);
                        stObj.soloKey = rk;
                        stObj.soloLabel = route ? route.label : rk;
                        window._renderRouteDiffSidebar();
                        window._renderRouteDiffDeck(false);
                        if (route && route.bbox) window._zoomRouteDiffBbox(route.bbox);
                        return;
                    }
                    window._renderRouteDiffSidebar();
                    window._renderRouteDiffDeck(false);
                } else if (!info || !info.object) {
                    if (stObj.soloKey) {
                        stObj.soloKey = null;
                        stObj.soloLabel = '';
                        window._renderRouteDiffSidebar();
                        window._renderRouteDiffDeck(false);
                    }
                }
            },
        });
    } else {
        const props = { layers: layers };
        if (recenter) {
            props.initialViewState = { ...viewState, transitionDuration: 400, _ts: Date.now() };
        }
        window._gtfsRouteDiffDeck.setProps(props);
        try { window._gtfsRouteDiffDeck.redraw(true); } catch (e) {}
    }
    window.resizeRouteDiffMap();
};

window.setRouteDiffMapTheme = function(isDark) {
    const nextDark = !!isDark;
    const changed = window._gtfsRouteDiffDark !== nextDark;
    window._gtfsRouteDiffDark = nextDark;
    if (window._gtfsRouteDiffDeck) {
        if (changed) {
            window._gtfsRouteDiffDeck.setProps({
                mapStyle: nextDark ? RDIFF_STYLE_DARK : RDIFF_STYLE_LIGHT,
            });
        }
        if (window._gtfsRouteDiffPayload) {
            window._renderRouteDiffDeck(false);
        }
    }
};

window.setRouteDiffDisplay = async function(opts) {
    window._gtfsRouteDiffOpts = {
        hide_unchanged: !!(opts && opts.hide_unchanged),
        show_rail_ref: !!(opts && opts.show_rail_ref),
    };
    if (window._gtfsRouteDiffOpts.show_rail_ref && window._gtfsRailGeojson === undefined) {
        try {
            const resp = await fetch('/api/gtfs-map/metro-reference');
            if (resp.ok) window._gtfsRailGeojson = (await resp.json()) || null;
        } catch (err) {
            console.error('Failed to load Metro reference:', err);
        }
    }
    if (window._gtfsRouteDiffPayload) {
        window._renderRouteDiffDeck(false);
    }
};

window.refreshRouteDiffMap = async function(sessionId, opts) {
    const seq = ++window._gtfsRouteDiffSyncSeq;
    if (window._gtfsRouteDiffAbort) {
        try { window._gtfsRouteDiffAbort.abort(); } catch (e) {}
    }
    const controller = new AbortController();
    window._gtfsRouteDiffAbort = controller;

    window._gtfsRouteDiffOpts = {
        hide_unchanged: !!(opts && opts.hide_unchanged),
        show_rail_ref: !!(opts && opts.show_rail_ref),
    };

    const fetchRetry = async (url) => {
        if (typeof window._fetchJsonWithRetry === 'function') {
            return window._fetchJsonWithRetry(url, controller.signal, 1);
        }
        const resp = await fetch(url, { signal: controller.signal });
        if (!resp.ok) throw new Error('HTTP ' + resp.status);
        return await resp.json();
    };

    try {
        const tasks = [fetchRetry('/api/route-diff/' + sessionId + '?t=' + Date.now())];
        if (window._gtfsRouteDiffOpts.show_rail_ref && window._gtfsRailGeojson === undefined) {
            tasks.push(
                fetchRetry('/api/gtfs-map/metro-reference').then(railData => {
                    window._gtfsRailGeojson = railData || null;
                })
            );
        }
        const results = await Promise.all(tasks);
        if (seq !== window._gtfsRouteDiffSyncSeq) return;

        const payload = results[0];
        window._gtfsRouteDiffPayload = payload;
        window._gtfsRouteDiffSplitCache = null;

        const hasChanged = (payload?.routes || []).some(r => r.status !== 'unchanged');
        window._gtfsRouteDiffState.filter = hasChanged ? 'changed' : 'all';
        window._gtfsRouteDiffState.soloKey = null;
        window._gtfsRouteDiffState.soloLabel = '';
        window._gtfsRouteDiffState.hoverKey = null;
        window._gtfsRouteDiffState.hoverSource = null;

        window._renderRouteDiffSidebar();
        window._renderRouteDiffDeck(!!(opts && opts.recenter));
    } catch (err) {
        if (err && err.name === 'AbortError') return;
        console.error('Failed to refresh route diff map:', err);
    }
};
