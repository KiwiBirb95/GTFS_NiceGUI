window.GtfsMapCommon = (function () {
    const STYLE_LIGHT = 'https://basemaps.cartocdn.com/gl/positron-gl-style/style.json';
    const STYLE_DARK = 'https://basemaps.cartocdn.com/gl/dark-matter-gl-style/style.json';

    let _railPromise = null;

    function escHtml(str) {
        return String(str == null ? '' : str)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    async function fetchJsonWithRetry(url, signal, retries = 1) {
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

    async function loadRailGeojson(signal) {
        if (window._gtfsRailGeojson !== undefined) {
            return window._gtfsRailGeojson;
        }
        if (!_railPromise) {
            _railPromise = fetchJsonWithRetry('/api/gtfs-map/metro-reference', undefined, 1)
                .then((data) => {
                    window._gtfsRailGeojson = data || null;
                    return window._gtfsRailGeojson;
                })
                .catch((err) => {
                    console.error('Failed to load Metro reference:', err);
                    return null;
                })
                .finally(() => {
                    _railPromise = null;
                });
        }
        if (!signal) {
            return _railPromise;
        }
        return await Promise.race([
            _railPromise,
            new Promise((_, reject) => {
                if (signal.aborted) {
                    const abortErr = new Error('Aborted');
                    abortErr.name = 'AbortError';
                    reject(abortErr);
                    return;
                }
                signal.addEventListener(
                    'abort',
                    () => {
                        const abortErr = new Error('Aborted');
                        abortErr.name = 'AbortError';
                        reject(abortErr);
                    },
                    { once: true }
                );
            }),
        ]);
    }

    function zoomDeckToBbox(deckInst, containerId, bbox, transitionDuration = 450) {
        if (!bbox || bbox.length < 4 || !deckInst) return;
        const [minLon, minLat, maxLon, maxLat] = bbox;
        const centerLon = (minLon + maxLon) / 2;
        const centerLat = (minLat + maxLat) / 2;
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
                longitude: centerLon,
                latitude: centerLat,
                zoom: zoom,
                pitch: 0,
                transitionDuration: transitionDuration,
                _ts: Date.now(),
            },
        });
    }

    function recenterDeckFromBboxes(deckInst, containerId, bboxes, fallbackPayload, transitionDuration = 450) {
        if (!deckInst || !fallbackPayload) return;
        let minLon = Infinity, minLat = Infinity, maxLon = -Infinity, maxLat = -Infinity;
        let found = false;
        for (const bbox of (bboxes || [])) {
            if (!bbox || bbox.length < 4) continue;
            found = true;
            minLon = Math.min(minLon, bbox[0]);
            minLat = Math.min(minLat, bbox[1]);
            maxLon = Math.max(maxLon, bbox[2]);
            maxLat = Math.max(maxLat, bbox[3]);
        }
        if (found) {
            zoomDeckToBbox(deckInst, containerId, [minLon, minLat, maxLon, maxLat], transitionDuration);
        } else {
            deckInst.setProps({
                initialViewState: {
                    longitude: fallbackPayload.center_lon ?? -118.2437,
                    latitude: fallbackPayload.center_lat ?? 34.0522,
                    zoom: fallbackPayload.zoom ?? 10,
                    pitch: 0,
                    transitionDuration: 400,
                    _ts: Date.now(),
                },
            });
        }
    }

    function resizeDeck(deckInst) {
        requestAnimationFrame(() => {
            try { window.dispatchEvent(new Event('resize')); } catch (e) {}
            try { deckInst?.getMapboxMap?.()?.resize?.(); } catch (e) {}
            try { deckInst?.redraw?.(true); } catch (e) {}
        });
    }

    return {
        STYLE_LIGHT,
        STYLE_DARK,
        escHtml,
        fetchJsonWithRetry,
        loadRailGeojson,
        zoomDeckToBbox,
        recenterDeckFromBboxes,
        resizeDeck,
    };
})();
