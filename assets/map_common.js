// Helpers shared by map.js, route_diff_map.js and schedule.js. Must load before them.
(function () {
    const MAP_STYLE_LIGHT = 'https://basemaps.cartocdn.com/gl/positron-gl-style/style.json';
    const MAP_STYLE_DARK = 'https://basemaps.cartocdn.com/gl/dark-matter-gl-style/style.json';

    function escapeHtml(str) {
        return String(str ?? '')
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    function mapStyle(isDark) {
        return isDark ? MAP_STYLE_DARK : MAP_STYLE_LIGHT;
    }

    // Fly a deck to a [minLon, minLat, maxLon, maxLat] box, sized for its container.
    function zoomToBbox(deckInst, containerId, bbox, transitionDuration) {
        if (!bbox || bbox.length < 4 || !deckInst) return;
        const [minLon, minLat, maxLon, maxLat] = bbox;
        const container = document.getElementById(containerId);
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
        deckInst.setProps({
            initialViewState: {
                longitude: (minLon + maxLon) / 2,
                latitude: (minLat + maxLat) / 2,
                zoom: zoom,
                pitch: 0,
                transitionDuration: transitionDuration,
                _ts: Date.now(),
            },
        });
    }

    // Zoom to the box around all given boxes, or to the payload's default centre if there are none.
    function recenter(deckInst, containerId, bboxes, payload, transitionDuration) {
        const boxes = bboxes.filter(Boolean);
        if (boxes.length > 0) {
            const box = [Infinity, Infinity, -Infinity, -Infinity];
            for (const b of boxes) {
                box[0] = Math.min(box[0], b[0]);
                box[1] = Math.min(box[1], b[1]);
                box[2] = Math.max(box[2], b[2]);
                box[3] = Math.max(box[3], b[3]);
            }
            zoomToBbox(deckInst, containerId, box, transitionDuration);
            return;
        }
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

    // Takes a getter because the deck may be created before the next frame runs.
    function resizeDeck(getDeck) {
        requestAnimationFrame(() => {
            try { window.dispatchEvent(new Event('resize')); } catch (e) {}
            try { getDeck()?.getMapboxMap?.()?.resize?.(); } catch (e) {}
            try { getDeck()?.redraw?.(true); } catch (e) {}
        });
    }

    async function fetchJson(url, signal, retries = 1) {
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
    }

    // Metro rail overlay, fetched once and shared by both maps.
    async function loadRailReference(signal) {
        if (window._gtfsRailGeojson === undefined) {
            window._gtfsRailGeojson = (await fetchJson('/api/gtfs-map/metro-reference', signal)) || null;
        }
    }

    window.gtfsMapCommon = { escapeHtml, mapStyle, zoomToBbox, recenter, resizeDeck, fetchJson, loadRailReference };
})();
