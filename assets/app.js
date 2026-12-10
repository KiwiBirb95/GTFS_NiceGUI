window.syncGtfsTheme = function() {
    if (!document.body) return;
    const isDark = document.body.classList.contains('body--dark');
    const mode = isDark ? 'dark' : 'light';
    document.documentElement.setAttribute('data-ag-theme-mode', mode);
    document.body.setAttribute('data-ag-theme-mode', mode);
    document.querySelectorAll('.nicegui-aggrid').forEach((el) => {
        el.setAttribute('data-ag-theme-mode', mode);
    });
    if (typeof window.setGtfsMapTheme === 'function') {
        window.setGtfsMapTheme(isDark);
    }
    if (typeof window.setRouteDiffMapTheme === 'function') {
        window.setRouteDiffMapTheme(isDark);
    }
};

(function initGtfsThemeObserver() {
    const attach = () => {
        if (!document.body) return;
        window.syncGtfsTheme();
        if (!window._gtfsThemeObserver) {
            window._gtfsThemeObserver = new MutationObserver(() => window.syncGtfsTheme());
            window._gtfsThemeObserver.observe(document.body, {
                attributes: true,
                attributeFilter: ['class'],
            });
        }
    };
    if (document.body) {
        attach();
    } else {
        document.addEventListener('DOMContentLoaded', attach, { once: true });
    }
})();

window._gtfsDiffSyncEnabled = true;
window._gtfsDiffScrollAbort = null;
window._gtfsDiffScrollRetry = null;
window._gtfsDiffScrollTargets = null;
window.setupGtfsDiffScrollSync = function(enabled, retryCount) {
    if (typeof enabled === 'boolean') {
        window._gtfsDiffSyncEnabled = enabled;
    }
    if (window._gtfsDiffScrollRetry) {
        clearTimeout(window._gtfsDiffScrollRetry);
        window._gtfsDiffScrollRetry = null;
    }
    if (!window._gtfsDiffSyncEnabled) {
        if (window._gtfsDiffScrollAbort) {
            window._gtfsDiffScrollAbort.abort();
            window._gtfsDiffScrollAbort = null;
        }
        window._gtfsDiffScrollTargets = null;
        return;
    }

    const gridA = document.querySelector('.diff-grid-a');
    const gridB = document.querySelector('.diff-grid-b');
    const vA = gridA && (gridA.querySelector('.ag-grid-viewport') || gridA.querySelector('.ag-body-viewport'));
    const vB = gridB && (gridB.querySelector('.ag-grid-viewport') || gridB.querySelector('.ag-body-viewport'));
    if (!vA || !vB) {
        if (window._gtfsDiffScrollAbort) {
            window._gtfsDiffScrollAbort.abort();
            window._gtfsDiffScrollAbort = null;
        }
        window._gtfsDiffScrollTargets = null;
        const attempt = retryCount || 0;
        if (attempt < 25) {
            window._gtfsDiffScrollRetry = setTimeout(
                () => window.setupGtfsDiffScrollSync(undefined, attempt + 1),
                100
            );
        }
        return;
    }

    if (
        window._gtfsDiffScrollAbort &&
        window._gtfsDiffScrollTargets &&
        window._gtfsDiffScrollTargets.vA === vA &&
        window._gtfsDiffScrollTargets.vB === vB
    ) {
        return;
    }

    if (window._gtfsDiffScrollAbort) {
        window._gtfsDiffScrollAbort.abort();
        window._gtfsDiffScrollAbort = null;
    }

    const ac = new AbortController();
    window._gtfsDiffScrollAbort = ac;
    window._gtfsDiffScrollTargets = { vA, vB };

    const unifiedViewport = vA.classList.contains('ag-grid-viewport') && vB.classList.contains('ag-grid-viewport');
    const hA = unifiedViewport ? vA : gridA.querySelector('.ag-body-horizontal-scroll-viewport');
    const hB = unifiedViewport ? vB : gridB.querySelector('.ag-body-horizontal-scroll-viewport');

    let activeV = null;
    let timerV = null;
    let activeH = null;
    let timerH = null;

    ac.signal.addEventListener('abort', () => {
        if (timerV) clearTimeout(timerV);
        if (timerH) clearTimeout(timerH);
    });

    const releaseOtherLeader = (otherV, otherH) => {
        if (activeV === otherV) activeV = null;
        if (activeH === otherH) activeH = null;
    };
    const interactOpts = { passive: true, capture: true, signal: ac.signal };
    for (const evt of ['pointerdown', 'wheel', 'touchstart']) {
        gridA.addEventListener(evt, () => releaseOtherLeader(vB, hB), interactOpts);
        gridB.addEventListener(evt, () => releaseOtherLeader(vA, hA), interactOpts);
    }

    const syncV = (src, dst) => {
        if (activeV && activeV !== src) return;
        if (Math.abs(dst.scrollTop - src.scrollTop) <= 0.5) return;
        activeV = src;
        if (timerV) clearTimeout(timerV);
        timerV = setTimeout(() => { activeV = null; }, 120);
        dst.scrollTop = src.scrollTop;
    };

    const syncH = (src, dst) => {
        if (!src || !dst) return;
        if (activeH && activeH !== src) return;
        if (Math.abs(dst.scrollLeft - src.scrollLeft) <= 0.5) return;
        activeH = src;
        if (timerH) clearTimeout(timerH);
        timerH = setTimeout(() => { activeH = null; }, 120);
        dst.scrollLeft = src.scrollLeft;
    };

    const scrollOpts = { passive: true, signal: ac.signal };
    if (unifiedViewport) {
        vA.addEventListener('scroll', () => {
            syncV(vA, vB);
            syncH(vA, vB);
        }, scrollOpts);
        vB.addEventListener('scroll', () => {
            syncV(vB, vA);
            syncH(vB, vA);
        }, scrollOpts);
    } else {
        vA.addEventListener('scroll', () => syncV(vA, vB), scrollOpts);
        vB.addEventListener('scroll', () => syncV(vB, vA), scrollOpts);
        if (hA && hB) {
            hA.addEventListener('scroll', () => syncH(hA, hB), scrollOpts);
            hB.addEventListener('scroll', () => syncH(hB, hA), scrollOpts);
        }
    }
};
