const GTFS_MAP_STYLE_LIGHT = 'https://basemaps.cartocdn.com/gl/positron-gl-style/style.json';
const GTFS_MAP_STYLE_DARK = 'https://basemaps.cartocdn.com/gl/dark-matter-gl-style/style.json';

window._gtfsDeck = null;
window._gtfsMapPayload = null;
window._gtfsHighlighted = null;
window._gtfsMapDark = false;
window._gtfsLayerState = {};
window._gtfsLayerPanelOpen = null;
window._gtfsActiveSidebarFeed = null;
window._gtfsHover = null;
window._gtfsFeedCache = { feed_a: null, feed_b: null };
window._gtfsRailGeojson = undefined;
window._gtfsSyncSeq = 0;
window._gtfsFetchAbort = null;
window._gtfsDisplayOpts = { show_stops: false, show_rail_ref: false, use_route_colors: true };

window._bumpLayerVis = function(st) {
    if (st) st.visVersion = (st.visVersion || 0) + 1;
};

window._getFeedFallbackRgb = function(feed) {
    if (feed && feed.stop_color && feed.stop_color.length >= 3) {
        return feed.stop_color.slice(0, 3);
    }
    return (feed && feed.feed === 'Feed B') ? [235, 110, 30] : [0, 114, 206];
};

window._buildClusteredEndpoints = function(endpointPaths, feedName) {
    const rawPts = [];
    for (const d of (endpointPaths || [])) {
        if (!d.path || d.path.length < 2) continue;
        rawPts.push({ pos: d.path[0], kind: 'start', route: d.route_name, shape: d.shape_id_str });
        rawPts.push({ pos: d.path[d.path.length - 1], kind: 'end', route: d.route_name, shape: d.shape_id_str });
    }
    const threshSq = 0.0012 * 0.0012;
    const clusters = [];
    for (const pt of rawPts) {
        let hit = null;
        for (const cl of clusters) {
            const dx = pt.pos[0] - cl.lon;
            const dy = pt.pos[1] - cl.lat;
            if ((dx * dx + dy * dy) <= threshSq) {
                hit = cl;
                break;
            }
        }
        if (hit) {
            hit.sumLon += pt.pos[0];
            hit.sumLat += pt.pos[1];
            hit.count += 1;
            hit.lon = hit.sumLon / hit.count;
            hit.lat = hit.sumLat / hit.count;
            if (pt.kind === 'start') hit.starts.push(pt.shape);
            else hit.ends.push(pt.shape);
        } else {
            clusters.push({
                sumLon: pt.pos[0],
                sumLat: pt.pos[1],
                count: 1,
                lon: pt.pos[0],
                lat: pt.pos[1],
                route: pt.route,
                starts: pt.kind === 'start' ? [pt.shape] : [],
                ends: pt.kind === 'end' ? [pt.shape] : [],
            });
        }
    }
    return clusters.map(cl => {
        const hasS = cl.starts.length > 0;
        const hasE = cl.ends.length > 0;
        const kind = (hasS && hasE) ? 'both' : (hasS ? 'start' : 'end');
        const glyph = kind === 'both' ? 'S/E' : (hasS ? 'S' : 'E');
        const color = kind === 'both' ? [99, 102, 241, 255] : (hasS ? [16, 185, 129, 255] : [239, 68, 68, 255]);
        const title = kind === 'both' ? 'Start & End Terminal' : (hasS ? 'Start Point' : 'End Point');
        const detail = [];
        if (hasS) detail.push('Starts: ' + cl.starts.slice(0, 3).join(', ') + (cl.starts.length > 3 ? '…' : ''));
        if (hasE) detail.push('Ends: ' + cl.ends.slice(0, 3).join(', ') + (cl.ends.length > 3 ? '…' : ''));
        return {
            pos: [cl.lon, cl.lat],
            kind,
            glyph,
            color,
            tooltip_text:
                title + '\nFeed: ' + feedName +
                '\nRoute: ' + cl.route +
                '\n' + detail.join('\n') +
                '\nCoord: ' + cl.lat.toFixed(5) + ', ' + cl.lon.toFixed(5),
        };
    });
};

window._syncLayerPanelHoverHighlight = function() {
    const panel = document.getElementById('gtfs-layer-panel');
    if (!panel) return;
    panel.querySelectorAll('.gtfs-lp-map-hover').forEach(el => el.classList.remove('gtfs-lp-map-hover'));
    const hv = window._gtfsHover;
    if (!hv || hv.source !== 'map' || hv.feed !== window._gtfsActiveSidebarFeed) return;
    if (hv.routeKey) {
        const rEl = panel.querySelector('[data-route-row="' + CSS.escape(hv.routeKey) + '"]');
        if (rEl) rEl.classList.add('gtfs-lp-map-hover');
    }
    if (hv.shapeIds) {
        for (const sid of hv.shapeIds) {
            const sEl = panel.querySelector('[data-shape-row="' + CSS.escape(sid) + '"]');
            if (sEl) sEl.classList.add('gtfs-lp-map-hover');
        }
    }
};

window._setGtfsHover = function(nextHover, clearOnlySource) {
    const cur = window._gtfsHover;
    if (!nextHover) {
        if (!cur) return;
        if (clearOnlySource && cur.source !== clearOnlySource) return;
        window._gtfsHover = null;
        window._syncLayerPanelHoverHighlight();
        window._renderGtfsDeckLayers(false);
        return;
    }
    if (
        cur &&
        cur.feed === nextHover.feed &&
        cur.key === nextHover.key &&
        cur.source === nextHover.source
    ) {
        return;
    }
    window._gtfsHover = nextHover;
    window._syncLayerPanelHoverHighlight();
    window._renderGtfsDeckLayers(false);
};

window._escGtfsHtml = function(str) {
    return String(str ?? '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
};

window._getLayerState = function(feedName) {
    if (!window._gtfsLayerState[feedName]) {
        window._gtfsLayerState[feedName] = {
            gen: -1,
            hidden: new Set(),
            soloKey: null,
            soloLabel: '',
            soloPrev: null,
            expanded: new Set(),
            search: '',
            visVersion: 0,
            _cacheKey: null,
            _visiblePaths: null,
            _visibleStops: null,
        };
    }
    return window._gtfsLayerState[feedName];
};

window._getFeedAllShapeIds = function(feed) {
    const ids = [];
    for (const r of (feed.routes || [])) {
        for (const sh of (r.shapes || [])) {
            ids.push(sh.shape_id);
        }
    }
    if (ids.length === 0 && feed.paths) {
        for (const p of feed.paths) {
            ids.push(p.shape_id_str);
        }
    }
    return ids;
};

window._filterFeedRoutes = function(feed, search) {
    const q = (search || '').trim().toLowerCase();
    const out = [];
    for (const r of (feed.routes || [])) {
        if (!q) {
            out.push({ route: r, shapes: r.shapes || [], forceExpand: false });
            continue;
        }
        const routeMatch =
            (r.label || '').toLowerCase().includes(q) ||
            (r.short_name || '').toLowerCase().includes(q) ||
            (r.long_name || '').toLowerCase().includes(q) ||
            (r.key || '').toLowerCase().includes(q);
        const matchingShapes = (r.shapes || []).filter(sh =>
            (sh.shape_id || '').toLowerCase().includes(q) ||
            (sh.headsign || '').toLowerCase().includes(q) ||
            (sh.direction || '').toLowerCase().includes(q)
        );
        if (routeMatch) {
            out.push({ route: r, shapes: r.shapes || [], forceExpand: false });
        } else if (matchingShapes.length > 0) {
            out.push({ route: r, shapes: matchingShapes, forceExpand: true });
        }
    }
    return out;
};

window._syncLayerStateWithPayload = function(payload) {
    const feeds = [...(payload.feeds || [])].sort((a, b) => a.feed.localeCompare(b.feed));
    const feedNames = feeds.map(f => f.feed);
    for (const f of feeds) {
        const st = window._getLayerState(f.feed);
        const validIds = new Set(window._getFeedAllShapeIds(f));
        if (st.gen !== f.gen) {
            st.gen = f.gen;
            st.hidden = new Set();
            st.soloKey = null;
            st.soloLabel = '';
            st.soloPrev = null;
            st.expanded = new Set();
            window._bumpLayerVis(st);
        } else {
            let changed = false;
            for (const hid of Array.from(st.hidden)) {
                if (!validIds.has(hid)) {
                    st.hidden.delete(hid);
                    changed = true;
                }
            }
            if (changed) window._bumpLayerVis(st);
        }
    }

    if (feeds.length > 0 && window._gtfsLayerPanelOpen === null) {
        window._gtfsLayerPanelOpen = true;
    }
    if (!feedNames.includes(window._gtfsActiveSidebarFeed)) {
        window._gtfsActiveSidebarFeed = feedNames.length > 0 ? feedNames[0] : null;
    }

    const panel = document.getElementById('gtfs-layer-panel');
    if (panel) {
        const shouldCollapse = !window._gtfsLayerPanelOpen;
        const wasCollapsed = panel.classList.contains('gtfs-lp-collapsed');
        panel.classList.toggle('gtfs-lp-collapsed', shouldCollapse);
        if (wasCollapsed !== shouldCollapse) {
            window.resizeGtfsMap();
        }
    }
};

window._ensureLayerPanelListeners = function(panel) {
    if (!panel || panel.dataset.lpBound === '1') return;
    panel.dataset.lpBound = '1';

    const getActiveFeed = () => {
        const feeds = [...(window._gtfsMapPayload?.feeds || [])].sort((a, b) => a.feed.localeCompare(b.feed));
        return feeds.find(f => f.feed === window._gtfsActiveSidebarFeed) || feeds[0] || null;
    };

    const toggleSolo = (feed, key, label, targetShapeIds) => {
        const st = window._getLayerState(feed.feed);
        const allIds = window._getFeedAllShapeIds(feed);
        if (st.soloKey === key) {
            st.hidden = new Set(st.soloPrev || []);
            st.soloKey = null;
            st.soloLabel = '';
            st.soloPrev = null;
        } else {
            if (st.soloKey === null) {
                st.soloPrev = Array.from(st.hidden);
            }
            const keep = new Set(targetShapeIds);
            st.hidden = new Set(allIds.filter(id => !keep.has(id)));
            st.soloKey = key;
            st.soloLabel = label;
        }
        window._bumpLayerVis(st);
        window._renderLayerPanel();
        window._renderGtfsDeckLayers(false);
    };

    panel.addEventListener('input', (e) => {
        if (e.target && e.target.matches('[data-lp-search]')) {
            const feed = getActiveFeed();
            if (!feed) return;
            window._getLayerState(feed.feed).search = e.target.value || '';
            window._renderLayerPanel();
        }
    });

    panel.addEventListener('change', (e) => {
        const chk = e.target;
        if (!chk || !chk.matches('[data-lp-check]')) return;
        const feed = getActiveFeed();
        if (!feed) return;
        const st = window._getLayerState(feed.feed);
        st.soloKey = null;
        st.soloLabel = '';
        st.soloPrev = null;

        const kind = chk.dataset.lpCheck;
        if (kind === 'route') {
            const rkey = chk.dataset.routeKey;
            const route = (feed.routes || []).find(r => r.key === rkey);
            if (!route) return;
            for (const sh of (route.shapes || [])) {
                if (chk.checked) st.hidden.delete(sh.shape_id);
                else st.hidden.add(sh.shape_id);
            }
        } else if (kind === 'shape') {
            const sid = chk.dataset.shapeId;
            if (chk.checked) st.hidden.delete(sid);
            else st.hidden.add(sid);
        }
        window._bumpLayerVis(st);
        window._renderLayerPanel();
        window._renderGtfsDeckLayers(false);
    });

    panel.addEventListener('click', (e) => {
        const btn = e.target.closest('[data-lp-action]');
        if (!btn) return;
        const action = btn.dataset.lpAction;

        if (action === 'switch-feed') {
            window._gtfsActiveSidebarFeed = btn.dataset.feed;
            window._gtfsHover = null;
            window._renderLayerPanel();
            window._renderGtfsDeckLayers(false);
            return;
        }

        const feed = getActiveFeed();
        if (!feed) return;
        const st = window._getLayerState(feed.feed);
        const allIds = window._getFeedAllShapeIds(feed);

        if (action === 'all') {
            st.soloKey = null; st.soloLabel = ''; st.soloPrev = null;
            st.hidden.clear();
            window._bumpLayerVis(st);
            window._renderLayerPanel();
            window._renderGtfsDeckLayers(false);
        } else if (action === 'none') {
            st.soloKey = null; st.soloLabel = ''; st.soloPrev = null;
            st.hidden = new Set(allIds);
            window._bumpLayerVis(st);
            window._renderLayerPanel();
            window._renderGtfsDeckLayers(false);
        } else if (action === 'only-matching') {
            const groups = window._filterFeedRoutes(feed, st.search);
            const keep = new Set();
            for (const g of groups) {
                for (const sh of g.shapes) keep.add(sh.shape_id);
            }
            st.soloKey = null; st.soloLabel = ''; st.soloPrev = null;
            st.hidden = new Set(allIds.filter(id => !keep.has(id)));
            window._bumpLayerVis(st);
            window._renderLayerPanel();
            window._renderGtfsDeckLayers(false);
        } else if (action === 'restore-solo') {
            if (st.soloPrev !== null) st.hidden = new Set(st.soloPrev);
            st.soloKey = null; st.soloLabel = ''; st.soloPrev = null;
            window._bumpLayerVis(st);
            window._renderLayerPanel();
            window._renderGtfsDeckLayers(false);
        } else if (action === 'toggle-expand') {
            const rkey = btn.dataset.routeKey;
            if (st.expanded.has(rkey)) st.expanded.delete(rkey);
            else st.expanded.add(rkey);
            window._renderLayerPanel();
        } else if (action === 'focus-route') {
            const rkey = btn.dataset.routeKey;
            const route = (feed.routes || []).find(r => r.key === rkey);
            if (st.expanded.has(rkey)) st.expanded.delete(rkey);
            else st.expanded.add(rkey);
            window._renderLayerPanel();
            if (route && route.bbox) window.zoomToGtfsBbox(route.bbox);
        } else if (action === 'solo-route') {
            const rkey = btn.dataset.routeKey;
            const route = (feed.routes || []).find(r => r.key === rkey);
            if (!route) return;
            const activating = st.soloKey !== 'route:' + rkey;
            toggleSolo(feed, 'route:' + rkey, route.label, (route.shapes || []).map(s => s.shape_id));
            if (activating && route.bbox) window.zoomToGtfsBbox(route.bbox);
        } else if (action === 'solo-shape') {
            const sid = btn.dataset.shapeId;
            const activating = st.soloKey !== 'shape:' + sid;
            toggleSolo(feed, 'shape:' + sid, sid, [sid]);
            if (activating) {
                for (const r of (feed.routes || [])) {
                    const sh = (r.shapes || []).find(s => s.shape_id === sid);
                    if (sh && sh.bbox) {
                        window.zoomToGtfsBbox(sh.bbox);
                        break;
                    }
                }
            }
        } else if (action === 'zoom-route') {
            const rkey = btn.dataset.routeKey;
            const route = (feed.routes || []).find(r => r.key === rkey);
            if (route && route.bbox) window.zoomToGtfsBbox(route.bbox);
        } else if (action === 'zoom-shape') {
            const rkey = btn.dataset.routeKey;
            const sid = btn.dataset.shapeId;
            const route = (feed.routes || []).find(r => r.key === rkey);
            const sh = route && (route.shapes || []).find(s => s.shape_id === sid);
            if (sh && sh.bbox) window.zoomToGtfsBbox(sh.bbox);
        }
    });

    panel.addEventListener('pointerover', (e) => {
        const row = e.target.closest('[data-hover-shapes]');
        if (!row) {
            window._setGtfsHover(null, 'list');
            return;
        }
        const feedName = row.dataset.hoverFeed;
        const key = row.dataset.hoverKey;
        let ids = [];
        try { ids = JSON.parse(row.dataset.hoverShapes || '[]'); } catch (err) { ids = []; }
        window._setGtfsHover({
            feed: feedName,
            key: key,
            shapeIds: new Set(ids),
            routeKey: row.dataset.routeKey || row.dataset.routeRow || null,
            source: 'list',
        });
    });

    panel.addEventListener('pointerleave', () => {
        window._setGtfsHover(null, 'list');
    });
};

window._ensureBadgeListeners = function(badge) {
    if (!badge || badge.dataset.hlBound === '1') return;
    badge.dataset.hlBound = '1';
    badge.addEventListener('click', (e) => {
        const btn = e.target.closest('[data-hl-action]');
        if (!btn) return;
        const hl = window._gtfsHighlighted;
        const action = btn.dataset.hlAction;
        if (action === 'clear' || !hl) {
            window._gtfsHighlighted = null;
            window._renderLayerPanel();
            window._renderGtfsDeckLayers(false);
            return;
        }
        const feeds = [...(window._gtfsMapPayload?.feeds || [])].sort((a, b) => a.feed.localeCompare(b.feed));
        const feed = feeds.find(f => f.feed === hl.feed);
        if (!feed) return;
        const st = window._getLayerState(feed.feed);
        const allIds = window._getFeedAllShapeIds(feed);

        let zoomBbox = null;
        if (action === 'hide-shape') {
            st.soloKey = null; st.soloLabel = ''; st.soloPrev = null;
            st.hidden.add(hl.shape_id);
            window._gtfsHighlighted = null;
        } else if (action === 'solo-shape') {
            if (st.soloKey === 'shape:' + hl.shape_id) {
                st.hidden = new Set(st.soloPrev || []);
                st.soloKey = null; st.soloLabel = ''; st.soloPrev = null;
            } else {
                if (st.soloKey === null) st.soloPrev = Array.from(st.hidden);
                st.hidden = new Set(allIds.filter(id => id !== hl.shape_id));
                st.soloKey = 'shape:' + hl.shape_id;
                st.soloLabel = hl.shape_id;
                for (const r of (feed.routes || [])) {
                    const sh = (r.shapes || []).find(s => s.shape_id === hl.shape_id);
                    if (sh && sh.bbox) {
                        zoomBbox = sh.bbox;
                        break;
                    }
                }
            }
        } else if (action === 'solo-route') {
            const route = (feed.routes || []).find(r => r.key === hl.route_key);
            if (route) {
                const key = 'route:' + route.key;
                if (st.soloKey === key) {
                    st.hidden = new Set(st.soloPrev || []);
                    st.soloKey = null; st.soloLabel = ''; st.soloPrev = null;
                } else {
                    if (st.soloKey === null) st.soloPrev = Array.from(st.hidden);
                    const keep = new Set((route.shapes || []).map(s => s.shape_id));
                    st.hidden = new Set(allIds.filter(id => !keep.has(id)));
                    st.soloKey = key;
                    st.soloLabel = route.label;
                    if (route.bbox) zoomBbox = route.bbox;
                }
            }
        }
        window._bumpLayerVis(st);
        window._gtfsActiveSidebarFeed = feed.feed;
        window._renderLayerPanel();
        window._renderGtfsDeckLayers(false);
        if (zoomBbox) window.zoomToGtfsBbox(zoomBbox);
    });
};

window._renderLayerPanel = function() {
    const panel = document.getElementById('gtfs-layer-panel');
    if (!panel) return;
    window._ensureLayerPanelListeners(panel);

    const topEl = panel.querySelector('.gtfs-lp-top');
    const tabsEl = panel.querySelector('[data-lp-tabs]');
    const searchEl = panel.querySelector('[data-lp-search]');
    const bulkEl = panel.querySelector('[data-lp-bulk]');
    const soloEl = panel.querySelector('[data-lp-solo]');
    const listEl = panel.querySelector('[data-lp-list]');
    if (!listEl) return;

    const feeds = [...(window._gtfsMapPayload?.feeds || [])].sort((a, b) => a.feed.localeCompare(b.feed));
    if (feeds.length === 0) {
        if (topEl) topEl.style.display = 'none';
        listEl.innerHTML = '<div class="gtfs-lp-empty">Upload a GTFS ZIP to toggle routes and shapes.</div>';
        return;
    }

    if (topEl) topEl.style.display = 'flex';
    const activeFeed = feeds.find(f => f.feed === window._gtfsActiveSidebarFeed) || feeds[0];
    window._gtfsActiveSidebarFeed = activeFeed.feed;
    const st = window._getLayerState(activeFeed.feed);

    // 1. Feed Tabs (only when Overlay Both shows 2 feeds)
    if (tabsEl) {
        if (feeds.length > 1) {
            tabsEl.style.display = 'flex';
            tabsEl.innerHTML = feeds.map(f => {
                const fst = window._getLayerState(f.feed);
                const allIds = window._getFeedAllShapeIds(f);
                const visCnt = allIds.filter(id => !fst.hidden.has(id)).length;
                const isActive = f.feed === activeFeed.feed;
                const dotColor = f.feed === 'Feed A' ? '#2563EB' : '#EA580C';
                return (
                    '<button type="button" class="gtfs-lp-tab ' + (isActive ? 'active' : '') + '" data-lp-action="switch-feed" data-feed="' + window._escGtfsHtml(f.feed) + '">' +
                    '<span class="gtfs-lp-tab-left"><span class="gtfs-lp-dot" style="background:' + dotColor + ';"></span><span>' + window._escGtfsHtml(f.feed) + '</span></span>' +
                    '<span style="font-variant-numeric:tabular-nums;">' + visCnt + '/' + allIds.length + '</span>' +
                    '</button>'
                );
            }).join('');
        } else {
            tabsEl.style.display = 'none';
            tabsEl.innerHTML = '';
        }
    }

    // 2. Keep Search Input DOM element intact so focus/caret is never lost
    if (searchEl && searchEl.value !== st.search) {
        searchEl.value = st.search;
    }

    // 3. Bulk Actions + Visible Counter
    const allIds = window._getFeedAllShapeIds(activeFeed);
    const visCnt = allIds.filter(id => !st.hidden.has(id)).length;
    if (bulkEl) {
        const onlyMatchBtn = st.search.trim()
            ? '<button type="button" class="gtfs-lp-btn" data-lp-action="only-matching">Only Matching</button>'
            : '';
        bulkEl.innerHTML =
            '<button type="button" class="gtfs-lp-btn" data-lp-action="all">All</button>' +
            '<button type="button" class="gtfs-lp-btn" data-lp-action="none">None</button>' +
            onlyMatchBtn +
            '<span class="gtfs-lp-count">' + visCnt + ' / ' + allIds.length + ' visible</span>';
    }

    // 4. Solo Banner
    if (soloEl) {
        if (st.soloKey) {
            soloEl.style.display = 'flex';
            soloEl.innerHTML =
                '<span class="gtfs-lp-solo-label">Solo: ' + window._escGtfsHtml(st.soloLabel) + '</span>' +
                '<button type="button" class="gtfs-lp-btn" data-lp-action="restore-solo">Restore</button>';
        } else {
            soloEl.style.display = 'none';
            soloEl.innerHTML = '';
        }
    }

    // 5. Route -> Shape Tree
    const groups = window._filterFeedRoutes(activeFeed, st.search);
    if (groups.length === 0) {
        listEl.innerHTML = '<div class="gtfs-lp-empty">No routes or shapes match your filter.</div>';
        return;
    }

    const soloIconSvg = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="7"/><circle cx="12" cy="12" r="2.5" fill="currentColor"/></svg>';
    const zoomIconSvg = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="5"/><line x1="12" y1="2" x2="12" y2="6"/><line x1="12" y1="18" x2="12" y2="22"/><line x1="2" y1="12" x2="6" y2="12"/><line x1="18" y1="12" x2="22" y2="12"/></svg>';

    const hl = window._gtfsHighlighted;
    const useRouteColors = window._gtfsDisplayOpts ? window._gtfsDisplayOpts.use_route_colors !== false : true;
    const feedRgb = window._getFeedFallbackRgb(activeFeed);
    const htmlParts = [];
    const indeterminateKeys = [];

    for (const grp of groups) {
        const r = grp.route;
        const shapes = grp.shapes;
        const rShapes = r.shapes || [];
        const rVis = rShapes.filter(sh => !st.hidden.has(sh.shape_id)).length;
        const rAllChecked = rShapes.length > 0 && rVis === rShapes.length;
        const rPartial = rVis > 0 && rVis < rShapes.length;
        if (rPartial) indeterminateKeys.push(r.key);

        const isExpanded = grp.forceExpand || st.expanded.has(r.key);
        const rgb = (useRouteColors && r.color) ? r.color : feedRgb;
        const swatchBg = 'rgb(' + rgb[0] + ',' + rgb[1] + ',' + rgb[2] + ')';
        const rSoloActive = st.soloKey === 'route:' + r.key;
        const rHlActive = hl && hl.feed === activeFeed.feed && hl.route_key === r.key;
        const escFeed = window._escGtfsHtml(activeFeed.feed);
        const escRKey = window._escGtfsHtml(r.key);
        const rShapeJson = window._escGtfsHtml(JSON.stringify(rShapes.map(s => s.shape_id)));

        htmlParts.push(
            '<div class="gtfs-lp-route-row ' + (rHlActive ? 'gtfs-lp-active' : '') + '"' +
            ' data-route-row="' + escRKey + '"' +
            ' data-hover-feed="' + escFeed + '"' +
            ' data-hover-key="route:' + escRKey + '"' +
            ' data-hover-shapes="' + rShapeJson + '">' +
                '<button type="button" class="gtfs-lp-exp" data-lp-action="toggle-expand" data-route-key="' + escRKey + '" title="' + (isExpanded ? 'Collapse' : 'Expand') + '">' +
                    (isExpanded ? '&#9662;' : '&#9656;') +
                '</button>' +
                '<input type="checkbox" class="gtfs-lp-chk" data-lp-check="route" data-route-key="' + escRKey + '"' + (rAllChecked ? ' checked' : '') + ' />' +
                '<span class="gtfs-lp-swatch" style="background:' + swatchBg + ';"></span>' +
                '<div class="gtfs-lp-label-col" data-lp-action="focus-route" data-route-key="' + escRKey + '" title="' + window._escGtfsHtml(r.label) + '">' +
                    '<span class="gtfs-lp-title">' + window._escGtfsHtml(r.label) + '</span>' +
                '</div>' +
                '<span class="gtfs-lp-badge">' + rVis + '/' + rShapes.length + '</span>' +
                '<div class="gtfs-lp-actions">' +
                    '<button type="button" class="gtfs-lp-icon-btn ' + (rSoloActive ? 'solo-active' : '') + '" data-lp-action="solo-route" data-route-key="' + escRKey + '" title="Solo Route">' + soloIconSvg + '</button>' +
                    '<button type="button" class="gtfs-lp-icon-btn" data-lp-action="zoom-route" data-route-key="' + escRKey + '" title="Zoom to Route">' + zoomIconSvg + '</button>' +
                '</div>' +
            '</div>'
        );

        if (isExpanded) {
            for (const sh of shapes) {
                const sid = sh.shape_id;
                const escSid = window._escGtfsHtml(sid);
                const shChecked = !st.hidden.has(sid);
                const shSoloActive = st.soloKey === 'shape:' + sid;
                const shHlActive = hl && hl.feed === activeFeed.feed && hl.shape_id === sid;
                const shJson = window._escGtfsHtml(JSON.stringify([sid]));
                const subBits = [];
                if (sh.direction) subBits.push('Dir ' + sh.direction);
                if (sh.headsign) subBits.push(sh.headsign);
                subBits.push(sh.point_count + ' pts');
                const subText = subBits.join(' • ');

                htmlParts.push(
                    '<div class="gtfs-lp-shape-row ' + (shHlActive ? 'gtfs-lp-active' : '') + '"' +
                    ' data-shape-row="' + escSid + '"' +
                    ' data-route-key="' + escRKey + '"' +
                    ' data-hover-feed="' + escFeed + '"' +
                    ' data-hover-key="shape:' + escSid + '"' +
                    ' data-hover-shapes="' + shJson + '">' +
                        '<input type="checkbox" class="gtfs-lp-chk" data-lp-check="shape" data-shape-id="' + escSid + '"' + (shChecked ? ' checked' : '') + ' />' +
                        '<div class="gtfs-lp-label-col" data-lp-action="zoom-shape" data-route-key="' + escRKey + '" data-shape-id="' + escSid + '" title="' + escSid + ' — ' + window._escGtfsHtml(subText) + '">' +
                            '<span class="gtfs-lp-title">' + escSid + '</span>' +
                            '<span class="gtfs-lp-sub">' + window._escGtfsHtml(subText) + '</span>' +
                        '</div>' +
                        '<div class="gtfs-lp-actions">' +
                            '<button type="button" class="gtfs-lp-icon-btn ' + (shSoloActive ? 'solo-active' : '') + '" data-lp-action="solo-shape" data-shape-id="' + escSid + '" title="Solo Shape">' + soloIconSvg + '</button>' +
                            '<button type="button" class="gtfs-lp-icon-btn" data-lp-action="zoom-shape" data-route-key="' + escRKey + '" data-shape-id="' + escSid + '" title="Zoom to Shape">' + zoomIconSvg + '</button>' +
                        '</div>' +
                    '</div>'
                );
            }
        }
    }

    listEl.innerHTML = htmlParts.join('');
    for (const rkey of indeterminateKeys) {
        const chk = listEl.querySelector('[data-lp-check="route"][data-route-key="' + CSS.escape(rkey) + '"]');
        if (chk) chk.indeterminate = true;
    }
    window._syncLayerPanelHoverHighlight();
};

window.zoomToGtfsBbox = function(bbox) {
    if (!bbox || bbox.length < 4 || !window._gtfsDeck) return;
    const [minLon, minLat, maxLon, maxLat] = bbox;
    const centerLon = (minLon + maxLon) / 2;
    const centerLat = (minLat + maxLat) / 2;
    const container = document.getElementById('gtfs-map-container');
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
    window._gtfsDeck.setProps({
        initialViewState: {
            longitude: centerLon,
            latitude: centerLat,
            zoom: zoom,
            pitch: 0,
            transitionDuration: 450,
            _ts: Date.now(),
        },
    });
};

window.recenterGtfsVisible = function() {
    const payload = window._gtfsMapPayload;
    if (!payload || !window._gtfsDeck) return;
    let minLon = Infinity, minLat = Infinity, maxLon = -Infinity, maxLat = -Infinity;
    let found = false;
    for (const f of (payload.feeds || [])) {
        const st = window._getLayerState(f.feed);
        for (const p of (f.paths || [])) {
            if (st.hidden.has(p.shape_id_str) || !p.bbox) continue;
            found = true;
            minLon = Math.min(minLon, p.bbox[0]);
            minLat = Math.min(minLat, p.bbox[1]);
            maxLon = Math.max(maxLon, p.bbox[2]);
            maxLat = Math.max(maxLat, p.bbox[3]);
        }
    }
    if (found) {
        window.zoomToGtfsBbox([minLon, minLat, maxLon, maxLat]);
    } else {
        window._gtfsDeck.setProps({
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

window.toggleGtfsLayerPanel = function(forceOpen) {
    const panel = document.getElementById('gtfs-layer-panel');
    if (!panel) return;
    const next = typeof forceOpen === 'boolean' ? forceOpen : panel.classList.contains('gtfs-lp-collapsed');
    window._gtfsLayerPanelOpen = next;
    panel.classList.toggle('gtfs-lp-collapsed', !next);
    window.resizeGtfsMap();
};

window._renderGtfsDeckLayers = function(recenter) {
    const payload = window._gtfsMapPayload;
    if (!payload) return;
    if (!window.deck || !window.maplibregl) {
        setTimeout(() => window._renderGtfsDeckLayers(recenter), 150);
        return;
    }
    const container = document.getElementById('gtfs-map-container');
    if (!container) return;

    const isDark = !!(document.body && document.body.classList.contains('body--dark'));
    window._gtfsMapDark = isDark;

    const hl = window._gtfsHighlighted;
    const hlKey = hl ? (hl.feed + '|' + hl.shape_id) : 'none';
    const hv = window._gtfsHover;
    const hoverKey = hv ? (hv.feed + '|' + hv.key) : 'none';

    const badge = document.getElementById('gtfs-map-hl-badge');
    if (badge) {
        window._ensureBadgeListeners(badge);
        if (badge.dataset.hlKey !== hlKey) {
            badge.dataset.hlKey = hlKey;
            if (hl) {
                badge.style.display = 'flex';
                badge.innerHTML =
                    '<span><b>Highlighted:</b> ' + window._escGtfsHtml(hl.route_name) +
                    ' (' + window._escGtfsHtml(hl.shape_id) + ' &mdash; ' + window._escGtfsHtml(hl.feed) + ')</span>' +
                    '<button type="button" class="gtfs-hl-btn" data-hl-action="solo-route">Solo Route</button>' +
                    '<button type="button" class="gtfs-hl-btn" data-hl-action="solo-shape">Solo Shape</button>' +
                    '<button type="button" class="gtfs-hl-btn" data-hl-action="hide-shape">Hide</button>' +
                    '<button type="button" class="gtfs-hl-btn" data-hl-action="clear" title="Clear highlight">&times;</button>';
            } else {
                badge.style.display = 'none';
                badge.innerHTML = '';
            }
        }
    }

    const layers = [];

    if (payload.rail_geojson) {
        layers.push(new deck.GeoJsonLayer({
            id: 'la_metro_rail_ref',
            data: payload.rail_geojson,
            stroked: true,
            filled: false,
            opacity: isDark ? 0.24 : 0.14,
            lineWidthUnits: 'pixels',
            lineWidthMinPixels: 2,
            getLineColor: f => (f.properties && f.properties.line_color) || [100, 100, 100, 220],
            getLineWidth: 3,
            pickable: true
        }));
    }

    const showStops = window._gtfsDisplayOpts ? !!window._gtfsDisplayOpts.show_stops : true;
    const useRouteColors = window._gtfsDisplayOpts ? window._gtfsDisplayOpts.use_route_colors !== false : true;
    const feeds = payload.feeds || [];
    for (const f of feeds) {
        const feedRgb = window._getFeedFallbackRgb(f);
        const st = window._getLayerState(f.feed);
        const cacheKey = f.gen + '|' + (f._ver ?? 0) + '|' + (st.visVersion || 0) + '|' + (showStops ? '1' : '0');
        let visiblePaths = st._visiblePaths;
        let visibleStops = st._visibleStops;

        if (st._cacheKey !== cacheKey || !visiblePaths || !visibleStops) {
            visiblePaths = (f.paths || []).filter(d => !st.hidden.has(d.shape_id_str));
            const visibleShapeIds = new Set(visiblePaths.map(d => d.shape_id_str));
            if (!showStops) {
                visibleStops = [];
            } else {
                const feedHasShapes = (f.paths || []).length > 0 || (f.routes || []).length > 0;
                const shapeIdsList = f.shape_ids || [];
                const visibleIdxSet = new Set();
                for (let idx = 0; idx < shapeIdsList.length; idx++) {
                    if (!st.hidden.has(shapeIdsList[idx])) visibleIdxSet.add(idx);
                }
                visibleStops = (f.stops || []).filter(d => {
                    if (!feedHasShapes) return true;
                    if (d.si !== undefined) {
                        if (d.si === null) return true;
                        return d.si.length > 0 && d.si.some(idx => visibleIdxSet.has(idx));
                    }
                    if (d.s === null || d.s === undefined) return true;
                    return d.s.length > 0 && d.s.some(id => visibleShapeIds.has(id));
                });
            }
            st._cacheKey = cacheKey;
            st._visiblePaths = visiblePaths;
            st._visibleStops = visibleStops;
        }

        if (visiblePaths.length > 0) {
            layers.push(new deck.PathLayer({
                id: f.feed + '_paths',
                data: visiblePaths,
                getPath: d => d.path,
                getColor: d => {
                    const rgb = (useRouteColors && d.color) ? d.color : feedRgb;
                    if (hv) {
                        if (d.feed === hv.feed && hv.shapeIds.has(d.shape_id_str)) {
                            return [rgb[0], rgb[1], rgb[2], 255];
                        }
                        return [rgb[0], rgb[1], rgb[2], 45];
                    }
                    if (!hl) return [rgb[0], rgb[1], rgb[2], 220];
                    if (d.feed === hl.feed && d.shape_id_str === hl.shape_id) {
                        return [rgb[0], rgb[1], rgb[2], 255];
                    }
                    return [rgb[0], rgb[1], rgb[2], 35];
                },
                getWidth: d => {
                    if (hv) {
                        return (d.feed === hv.feed && hv.shapeIds.has(d.shape_id_str)) ? 6 : 2;
                    }
                    if (!hl) return 3;
                    return (d.feed === hl.feed && d.shape_id_str === hl.shape_id) ? 6 : 2;
                },
                widthUnits: 'pixels',
                widthScale: 1,
                widthMinPixels: 2,
                widthMaxPixels: 10,
                pickable: true,
                autoHighlight: false,
                updateTriggers: {
                    getColor: [hlKey, hoverKey, useRouteColors],
                    getWidth: [hlKey, hoverKey]
                }
            }));

            let focusPaths = null;
            if (hv && hv.feed === f.feed && hv.shapeIds) {
                focusPaths = visiblePaths.filter(d => hv.shapeIds.has(d.shape_id_str));
            } else if (hl && hl.feed === f.feed && hl.shape_id) {
                focusPaths = visiblePaths.filter(d => d.shape_id_str === hl.shape_id);
            }
            if (focusPaths && focusPaths.length > 0) {
                layers.push(new deck.PathLayer({
                    id: f.feed + '_paths_focus',
                    data: focusPaths,
                    getPath: d => d.path,
                    getColor: d => {
                        const rgb = (useRouteColors && d.color) ? d.color : feedRgb;
                        return [rgb[0], rgb[1], rgb[2], 255];
                    },
                    getWidth: 6,
                    widthUnits: 'pixels',
                    widthMinPixels: 4,
                    widthMaxPixels: 10,
                    pickable: false,
                }));
            }
        }

        if (visibleStops.length > 0) {
            const stopCol = f.stop_color || [0, 114, 206, 240];
            layers.push(new deck.ScatterplotLayer({
                id: f.feed + '_stops',
                data: visibleStops,
                getPosition: d => d.pos,
                getFillColor: stopCol,
                getRadius: 20,
                radiusMinPixels: 4,
                radiusMaxPixels: 8,
                pickable: true
            }));
        }

        let endpointPaths = [];
        if (hl && hl.feed === f.feed && hl.shape_id) {
            endpointPaths = visiblePaths.filter(d => d.shape_id_str === hl.shape_id);
        } else if (st.soloKey) {
            endpointPaths = visiblePaths;
        } else if (st.hidden.size > 0 && visiblePaths.length > 0 && visiblePaths.length <= 6) {
            endpointPaths = visiblePaths;
        }

        if (endpointPaths.length > 0) {
            const endpoints = window._buildClusteredEndpoints(endpointPaths, f.feed);
            if (endpoints.length > 0) {
                layers.push(new deck.ScatterplotLayer({
                    id: f.feed + '_endpoints',
                    data: endpoints,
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
                    id: f.feed + '_endpoints_labels',
                    data: endpoints,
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
    }

    const viewState = {
        longitude: payload.center_lon ?? -118.2437,
        latitude: payload.center_lat ?? 34.0522,
        zoom: payload.zoom ?? 10,
        pitch: 0
    };

    if (container.dataset.hoverLeaveBound !== '1') {
        container.dataset.hoverLeaveBound = '1';
        container.addEventListener('mouseleave', () => window._setGtfsHover(null, 'map'));
        container.addEventListener('pointerleave', () => window._setGtfsHover(null, 'map'));
    }

    if (!window._gtfsDeck) {
        window._gtfsDeck = new deck.DeckGL({
            container: container,
            map: maplibregl,
            mapStyle: isDark ? GTFS_MAP_STYLE_DARK : GTFS_MAP_STYLE_LIGHT,
            initialViewState: viewState,
            controller: true,
            layers: layers,
            getTooltip: ({ object }) => {
                if (!object) return null;
                let txt = object.tooltip_text || (object.properties && object.properties.tooltip_text);
                if (!txt && object.id !== undefined) {
                    txt = 'Feed: ' + (object._feed || '') + '\nStop: ' + (object.n || object.id) + '\nID: ' + object.id;
                }
                if (!txt) return null;
                return {
                    text: txt,
                    style: {
                        backgroundColor: '#1e293b',
                        color: '#f8fafc',
                        fontSize: '12px',
                        borderRadius: '6px',
                        padding: '6px 10px'
                    }
                };
            },
            onHover: (info, event) => {
                if (event && event.buttons) return;
                if (info && info.object && info.layer && info.layer.id.endsWith('_paths')) {
                    window._setGtfsHover({
                        feed: info.object.feed,
                        key: 'shape:' + info.object.shape_id_str,
                        shapeIds: new Set([info.object.shape_id_str]),
                        routeKey: info.object.route_key || null,
                        source: 'map',
                    });
                } else {
                    window._setGtfsHover(null, 'map');
                }
            },
            onClick: (info) => {
                if (info && info.object && info.layer && info.layer.id.endsWith('_paths')) {
                    window._gtfsHighlighted = {
                        feed: info.object.feed,
                        shape_id: info.object.shape_id_str,
                        route_key: info.object.route_key,
                        route_name: info.object.route_name
                    };
                    window._gtfsActiveSidebarFeed = info.object.feed;
                    if (info.object.route_key) {
                        window._getLayerState(info.object.feed).expanded.add(info.object.route_key);
                    }
                    window._renderLayerPanel();
                    window._renderGtfsDeckLayers(false);
                    const matchedFeed = (window._gtfsMapPayload?.feeds || []).find(f => f.feed === info.object.feed);
                    const matchedRoute = matchedFeed && info.object.route_key
                        ? (matchedFeed.routes || []).find(r => r.key === info.object.route_key)
                        : null;
                    const matchedShape = matchedRoute && info.object.shape_id_str
                        ? (matchedRoute.shapes || []).find(s => s.shape_id === info.object.shape_id_str)
                        : null;
                    const targetBbox = (matchedRoute && matchedRoute.bbox) || (matchedShape && matchedShape.bbox) || info.object.bbox;
                    if (targetBbox) window.zoomToGtfsBbox(targetBbox);
                    requestAnimationFrame(() => {
                        const panel = document.getElementById('gtfs-layer-panel');
                        if (!panel) return;
                        const row = panel.querySelector(
                            '[data-shape-row="' + CSS.escape(info.object.shape_id_str) + '"]'
                        ) || panel.querySelector(
                            '[data-route-row="' + CSS.escape(info.object.route_key || '') + '"]'
                        );
                        if (row && row.scrollIntoView) {
                            row.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
                        }
                    });
                } else if (!info || !info.object) {
                    if (window._gtfsHighlighted) {
                        window._gtfsHighlighted = null;
                        window._renderLayerPanel();
                        window._renderGtfsDeckLayers(false);
                    }
                }
            }
        });
    } else {
        const props = { layers: layers };
        if (recenter) {
            props.initialViewState = { ...viewState, transitionDuration: 400, _ts: Date.now() };
        }
        window._gtfsDeck.setProps(props);
        try {
            window._gtfsDeck.redraw(true);
        } catch (e) {}
    }
};

window.setGtfsMapTheme = function(isDark) {
    const nextDark = !!isDark;
    const changed = window._gtfsMapDark !== nextDark;
    window._gtfsMapDark = nextDark;
    if (window._gtfsDeck) {
        if (changed) {
            window._gtfsDeck.setProps({
                mapStyle: nextDark ? GTFS_MAP_STYLE_DARK : GTFS_MAP_STYLE_LIGHT,
            });
        }
        if (window._gtfsMapPayload) {
            window._renderGtfsDeckLayers(false);
        }
    }
};

window.resizeGtfsMap = function() {
    requestAnimationFrame(() => {
        try {
            window.dispatchEvent(new Event('resize'));
        } catch (e) {}
        try {
            window._gtfsDeck?.getMapboxMap?.()?.resize?.();
        } catch (e) {}
        try {
            window._gtfsDeck?.redraw?.(true);
        } catch (e) {}
    });
};

window._fetchJsonWithRetry = async function(url, signal, retries = 1) {
    let lastErr = null;
    for (let attempt = 0; attempt <= retries; attempt++) {
        try {
            const resp = await fetch(url, { signal });
            if (!resp.ok) {
                throw new Error('HTTP ' + resp.status);
            }
            return await resp.json();
        } catch (err) {
            if (err && err.name === 'AbortError') throw err;
            lastErr = err;
        }
    }
    throw lastErr || new Error('Fetch failed');
};

window.syncGtfsMap = async function(spec) {
    const seq = ++window._gtfsSyncSeq;
    if (window._gtfsFetchAbort) {
        try { window._gtfsFetchAbort.abort(); } catch (e) {}
    }
    const controller = new AbortController();
    window._gtfsFetchAbort = controller;

    try {
        window._gtfsDisplayOpts = {
            show_stops: !!spec.show_stops,
            show_rail_ref: !!spec.show_rail_ref,
            use_route_colors: spec.use_route_colors !== false,
        };

        const feedsSpec = spec.feeds || {};
        for (const pfx of ['feed_a', 'feed_b']) {
            if (!feedsSpec[pfx] || !feedsSpec[pfx].loaded) {
                window._gtfsFeedCache[pfx] = null;
            }
        }

        const tasks = [];
        for (const pfx of ['feed_a', 'feed_b']) {
            const fSpec = feedsSpec[pfx];
            if (!fSpec || !fSpec.active) continue;
            const cached = window._gtfsFeedCache[pfx];
            if (!cached || cached.ver !== fSpec.ver) {
                const url = '/api/gtfs-map/' + spec.session_id + '/' + pfx + '?v=' + fSpec.ver;
                tasks.push(
                    window._fetchJsonWithRetry(url, controller.signal, 1).then(feedData => {
                        if (feedData && feedData.stops) {
                            for (const s of feedData.stops) {
                                s._feed = feedData.feed || '';
                            }
                        }
                        if (feedData) feedData._ver = fSpec.ver;
                        window._gtfsFeedCache[pfx] = { ver: fSpec.ver, data: feedData };
                    })
                );
            }
        }

        if (spec.show_rail_ref && window._gtfsRailGeojson === undefined) {
            tasks.push(
                window._fetchJsonWithRetry('/api/gtfs-map/metro-reference', controller.signal, 1).then(railData => {
                    window._gtfsRailGeojson = railData || null;
                })
            );
        }

        if (tasks.length > 0) {
            await Promise.all(tasks);
        }
        if (seq !== window._gtfsSyncSeq) return;

        const getFeedObj = (pfx) => {
            const fSpec = feedsSpec[pfx];
            const cached = window._gtfsFeedCache[pfx];
            if (!fSpec || !fSpec.active || !cached || !cached.data) return null;
            const obj = cached.data;
            if (obj.feed) {
                obj.gen = fSpec.gen;
                obj._ver = fSpec.ver;
                return obj;
            }
            return null;
        };

        const dataA = getFeedObj('feed_a');
        const dataB = getFeedObj('feed_b');
        let feedsList;
        if (spec.mode === 'Overlay Both') {
            feedsList = (spec.overlay_top === 'Feed A' ? [dataB, dataA] : [dataA, dataB]).filter(Boolean);
        } else {
            feedsList = [dataA, dataB].filter(Boolean);
        }

        if (spec.clear_highlight) window._gtfsHighlighted = null;
        window._gtfsHover = null;

        window._gtfsMapPayload = {
            feeds: feedsList,
            rail_geojson: spec.show_rail_ref ? (window._gtfsRailGeojson || null) : null,
            center_lat: spec.center_lat ?? 34.0522,
            center_lon: spec.center_lon ?? -118.2437,
            zoom: spec.zoom ?? 10,
        };
        window._syncLayerStateWithPayload(window._gtfsMapPayload);
        window._renderLayerPanel();
        window._renderGtfsDeckLayers(!!spec.recenter);
    } catch (err) {
        if (err && err.name === 'AbortError') return;
        console.error('Failed to sync GTFS map:', err);
    }
};

window.refreshGtfsMap = async function(sessionId, recenter, clearHighlight) {
    try {
        if (clearHighlight) window._gtfsHighlighted = null;
        window._gtfsHover = null;
        const resp = await fetch('/api/gtfs-map/' + sessionId + '?t=' + Date.now());
        if (!resp.ok) return;
        window._gtfsMapPayload = await resp.json();
        window._syncLayerStateWithPayload(window._gtfsMapPayload);
        window._renderLayerPanel();
        window._renderGtfsDeckLayers(recenter);
    } catch (err) {
        console.error('Failed to refresh GTFS map:', err);
    }
};
