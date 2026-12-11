/**
 * GFS Hybrid Weather — Main Application Controller v2
 * - Dual-Page Intelligent City Search (Map + Forecast Page, Enter / ↑↓ / Mousedown Safe, XSS-Free)
 * - Full Snow Layer & Forecast Support (GFS Snow Depth + Snow Rate + Open-Meteo Snowfall)
 * - Dynamic Unit-Synced Legend & On-Map Value Badges
 * - Fixed Polling Closure & Cross-Day 48h Chart Axis
 */

(function () {
    'use strict';

    const PREF_KEY = 'gfs_wx_prefs_v2';
    const DEFAULT_PREFS = {
        tempUnit: 'C',
        windUnit: 'ms',
        opacity: 78,
        particles: 1800,
    };

    const state = {
        prefs: loadPrefs(),
        location: { name: '北京', lat: 39.9042, lon: 116.4074 },
        weather: null,
        glow: null,
        glowFocus: 'sunset',
        gfsMeta: null,
        health: null,
        presets: [],
        cityIndex: [],
        activeFrameIdx: 8,
        activeLayer: 'acc_snow',
        hourlyMetric: 'temp',
        playing: false,
        playTimer: null,
        mapEngine: null,
        pollTimer: null,
        hasLoadedInitialFrame: false,
        subs: [],
        activeSubId: null,
        subWeatherMap: new Map(),
        subStormsMap: new Map(),
        subStormsLoading: new Set(),
        subGlowMap: new Map(),
        subDayFilter: 'all',
        subStep: 1,
        subCondFilter: 'all',
        userPickedLocation: false,
    };

    const SUBS_LOCAL_KEY = 'gfs_wx_subs_v1';
    const LAST_LOC_KEY = 'gfs_wx_last_loc_v1';

    function loadSavedLocation() {
        try {
            const raw = localStorage.getItem(LAST_LOC_KEY);
            if (!raw) return null;
            const loc = JSON.parse(raw);
            if (loc && typeof loc.lat === 'number' && typeof loc.lon === 'number' && loc.name) {
                return loc;
            }
        } catch (_) {}
        return null;
    }

    function saveLastLocation(loc) {
        try {
            if (loc && typeof loc.lat === 'number' && typeof loc.lon === 'number') {
                localStorage.setItem(LAST_LOC_KEY, JSON.stringify({
                    name: String(loc.name || ''),
                    lat: Number(loc.lat),
                    lon: Number(loc.lon),
                }));
            }
        } catch (_) {}
    }

    function makeSubId(lat, lon) {
        return `${Number(lat).toFixed(2)},${Number(lon).toFixed(2)}`;
    }

    function esc(str) {
        return typeof window.escapeHtml === 'function'
            ? window.escapeHtml(str)
            : String(str == null ? '' : str).replace(/[&<>"']/g, (ch) => ({
                  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
              }[ch]));
    }

    function loadPrefs() {
        try {
            const raw = localStorage.getItem(PREF_KEY);
            return raw ? { ...DEFAULT_PREFS, ...JSON.parse(raw) } : { ...DEFAULT_PREFS };
        } catch (_) {
            return { ...DEFAULT_PREFS };
        }
    }

    function savePrefs() {
        try {
            localStorage.setItem(PREF_KEY, JSON.stringify(state.prefs));
        } catch (_) {}
    }

    function isDarkNow() {
        const mode = document.documentElement.getAttribute('data-theme');
        if (mode === 'dark') return true;
        if (mode === 'light') return false;
        return window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches;
    }

    function fmtTemp(c, showUnit = true) {
        if (c === null || c === undefined || Number.isNaN(Number(c))) return '--';
        const val = state.prefs.tempUnit === 'F' ? (Number(c) * 9) / 5 + 32 : Number(c);
        return `${Math.round(val * 10) / 10}${showUnit ? '°' : ''}`;
    }

    function fmtTempInt(c) {
        if (c === null || c === undefined || Number.isNaN(Number(c))) return '--';
        const val = state.prefs.tempUnit === 'F' ? (Number(c) * 9) / 5 + 32 : Number(c);
        return `${Math.round(val)}°`;
    }

    function fmtWind(ms) {
        if (ms === null || ms === undefined || Number.isNaN(Number(ms))) return '--';
        const v = Number(ms);
        if (state.prefs.windUnit === 'kmh') return `${(v * 3.6).toFixed(1)} km/h`;
        if (state.prefs.windUnit === 'kt') return `${(v * 1.94384).toFixed(1)} kt`;
        return `${v.toFixed(1)} m/s`;
    }

    function fmtWindDir(deg) {
        if (deg === null || deg === undefined || Number.isNaN(Number(deg))) return '--';
        const dirs = ['北', '东北', '东', '东南', '南', '西南', '西', '西北'];
        return dirs[Math.round(((Number(deg) % 360) / 45)) % 8];
    }

    function fmtBytes(bytes) {
        if (!bytes) return '0 B';
        const units = ['B', 'KB', 'MB', 'GB'];
        let i = 0;
        let v = Number(bytes);
        while (v >= 1024 && i < units.length - 1) {
            v /= 1024;
            i++;
        }
        return `${v.toFixed(i === 0 ? 0 : 2)} ${units[i]}`;
    }

    function fmtLocalTime(isoUtc) {
        if (!isoUtc) return '--';
        const d = new Date(isoUtc);
        if (Number.isNaN(d.getTime())) return isoUtc;
        const m = String(d.getMonth() + 1).padStart(2, '0');
        const day = String(d.getDate()).padStart(2, '0');
        const hh = String(d.getHours()).padStart(2, '0');
        const mm = String(d.getMinutes()).padStart(2, '0');
        return `${m}-${day} ${hh}:${mm}`;
    }

    function fmtWeekday(dateStr, idx) {
        if (idx === 0) return '今天';
        if (idx === 1) return '明天';
        const d = new Date(`${dateStr}T12:00:00`);
        const names = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];
        return `${dateStr.slice(5)} ${names[d.getDay()]}`;
    }

    function weatherSvg(iconKey) {
        const common = 'class="aui-icon sm" viewBox="0 0 24 24"';
        switch (iconKey) {
            case 'sun':
                return `<svg ${common} style="color:var(--warning)"><circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M4.93 4.93l1.41 1.41m11.32 11.32l1.41 1.41M2 12h2m16 0h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41"/></svg>`;
            case 'cloud-sun':
                return `<svg ${common} style="color:var(--accent)"><path d="M12 2v2m4.93 2.07-1.41 1.41M20 12h2M6.34 7.76 4.93 6.34"/><path d="M13 18H7a4 4 0 0 1-.5-7.97A5.5 5.5 0 0 1 17 11.5a3.25 3.25 0 0 1 0 6.5h-4z"/></svg>`;
            case 'rain':
            case 'rain-heavy':
            case 'drizzle':
                return `<svg ${common} style="color:var(--accent)"><path d="M16 13a4 4 0 0 0 0-8 5.5 5.5 0 0 0-10.7 1.6A3.5 3.5 0 0 0 6.5 13H16z"/><line x1="8" y1="17" x2="7" y2="21"/><line x1="12" y1="17" x2="11" y2="21"/><line x1="16" y1="17" x2="15" y2="21"/></svg>`;
            case 'snow':
            case 'sleet':
                return `<svg ${common} style="color:var(--teal)"><path d="M16 13a4 4 0 0 0 0-8 5.5 5.5 0 0 0-10.7 1.6A3.5 3.5 0 0 0 6.5 13H16z"/><circle cx="8" cy="18" r="1"/><circle cx="12" cy="19" r="1"/><circle cx="16" cy="18" r="1"/></svg>`;
            case 'storm':
                return `<svg ${common} style="color:var(--purple)"><path d="M16 13a4 4 0 0 0 0-8 5.5 5.5 0 0 0-10.7 1.6A3.5 3.5 0 0 0 6.5 13H16z"/><polyline points="13 13 10 18 14 18 11 22"/></svg>`;
            default:
                return `<svg ${common} style="color:var(--text-sec)"><path d="M17.5 19H7a4.5 4.5 0 0 1-.5-8.97A6 6 0 0 1 18.2 11a4 4 0 0 1-.7 8z"/></svg>`;
        }
    }

    // ==================== API CALLS ====================
    async function fetchJSON(url, opts) {
        const res = await fetch(url, opts);
        if (!res.ok) {
            const text = await res.text();
            throw new Error(text || `HTTP ${res.status}`);
        }
        return res.json();
    }

    async function loadPointWeather(lat, lon, name, forceRefresh = false) {
        state.location = {
            name: name || `${lat.toFixed(2)}°, ${lon.toFixed(2)}°`,
            lat,
            lon,
        };
        if (state.mapEngine) state.mapEngine.setMarker(lat, lon);
        document.getElementById('card-city-name').textContent = state.location.name;
        const coordStr = `${lat.toFixed(2)}°, ${lon.toFixed(2)}°`;
        const coordEl = document.getElementById('card-coords');
        coordEl.textContent = coordStr;
        coordEl.dataset.auiCopy = `${lat.toFixed(4)}, ${lon.toFixed(4)}`;

        try {
            const qs = new URLSearchParams({
                lat: String(lat),
                lon: String(lon),
                refresh: forceRefresh ? 'true' : 'false',
            });
            if (name) qs.set('name', name);

            const data = await fetchJSON(`/api/weather/point?${qs.toString()}`);
            state.weather = data;
            renderPointCard();
            renderForecastPage();
            loadGlowForecast(lat, lon, state.location.name, forceRefresh);
        } catch (err) {
            showToast(`天气拉取失败: ${err.message}`, { type: 'danger' });
        }
    }

    async function loadGlowForecast(lat, lon, name, forceRefresh = false) {
        const bodyEl = document.getElementById('forecast-glow-body');
        const azTag = document.getElementById('glow-az-tag');
        if (!bodyEl) return;
        try {
            const qs = new URLSearchParams({
                lat: String(lat),
                lon: String(lon),
                refresh: forceRefresh ? 'true' : 'false',
            });
            if (name) qs.set('name', name);
            const glow = await fetchJSON(`/api/glow?${qs.toString()}`);
            // 防止快速切换城市时的竞态覆盖
            if (Math.abs(Number(state.location.lat) - Number(lat)) > 0.05 || Math.abs(Number(state.location.lon) - Number(lon)) > 0.05) {
                return;
            }
            state.glow = glow;
            renderGlowCard();
        } catch (err) {
            if (azTag) {
                azTag.className = 'tag danger mono';
                azTag.textContent = '光路拉取失败';
            }
            bodyEl.innerHTML = `<div class="val-sub" style="color:var(--danger);padding:4px 2px;">朝晚霞光路采样失败：${esc(err.message)}</div>`;
        }
    }

    function renderGlowCard() {
        const bodyEl = document.getElementById('forecast-glow-body');
        const azTag = document.getElementById('glow-az-tag');
        const g = state.glow;
        if (!bodyEl || !g) return;

        const days = g.days || [];
        if (!days.length) {
            bodyEl.innerHTML = '<div class="val-sub">暂无朝晚霞预报数据</div>';
            return;
        }

        const today = days[0];
        const ss = today.sunset || {};
        const sr = today.sunrise || {};
        const focus = state.glowFocus === 'sunrise' ? sr : ss;
        const isSunset = focus.kind !== 'sunrise';

        if (azTag) {
            const topScore = Math.max(Number(ss.score || 0), Number(sr.score || 0));
            azTag.className = `tag ${topScore >= 85 ? 'danger' : topScore >= 70 ? 'warning' : 'neutral'} mono`;
            azTag.textContent = `日出 ${g.sunrise_azimuth ?? '--'}° · 日落 ${g.sunset_azimuth ?? '--'}°`;
        }

        const buildTwinTile = (ev, key) => {
            const focused = state.glowFocus === key;
            const icon = key === 'sunset' ? '🌇' : '🌅';
            const subLabel = key === 'sunset' ? '今日晚霞' : '今日朝霞';
            const midLbl = key === 'sunset' ? `日落 ${ev.sun_time || '--'}` : `日出 ${ev.sun_time || '--'}`;
            const endLbl = key === 'sunset' ? `蓝调止 ${ev.window_end || '--'}` : `霞散 ${ev.window_end || '--'}`;
            return `
                <div class="glow-hero-tile ${focused ? 'focused' : ''}" data-glow-pick="${key}" role="button" tabindex="0">
                    <div class="glow-tile-top">
                        <div style="display:flex;align-items:center;gap:6px;">
                            <span style="font-size:15px;">${icon}</span>
                            <strong style="font-size:14px;">${subLabel}</strong>
                            <span class="tag ${esc(ev.tone || 'neutral')}">${esc(ev.level || '--')}</span>
                        </div>
                        <div class="glow-score-num mono" style="color:${esc(ev.color || 'var(--text)')};">${Number(ev.score || 0)}<span style="font-size:12px;font-weight:600;color:var(--text-sec);"> 分</span></div>
                    </div>
                    <div class="glow-sky-strip" style="background-image:${ev.sky_grad || 'linear-gradient(90deg,#8e8e93,#c7c7cc)'};"></div>
                    <div class="glow-sky-ticks mono">
                        <span>起 ${esc(ev.window_start || '--')}</span>
                        <span style="color:${esc(ev.color || 'var(--text)')};font-weight:700;">${esc(midLbl)}</span>
                        <span>${esc(endLbl)}</span>
                    </div>
                    <div class="val-sub" style="font-size:11px;">${esc(ev.palette_name || '')} · ${esc(ev.summary_reason || '')}</div>
                </div>
            `;
        };

        const fac = focus.factors || {};
        const dirLbl = isSunset ? `西侧光路开窗 (${g.sunset_azimuth ?? 250}°)` : `东侧光路开窗 (${g.sunrise_azimuth ?? 110}°)`;
        const factorsSpec = [
            ['高云画布 (>6km)', fac.high_cloud || 0, 'linear-gradient(90deg,#ff6b35,#ff375f)'],
            ['中云层次 (2~6km)', fac.mid_cloud || 0, 'linear-gradient(90deg,#ffb347,#ff6b35)'],
            [dirLbl, fac.light_path || 0, 'linear-gradient(90deg,#30b0c7,#007aff)'],
            ['大气通透度', fac.clarity || 0, 'linear-gradient(90deg,#34c759,#30b0c7)'],
        ];
        const factorsHtml = factorsSpec.map(([lbl, val, grad]) => {
            const pct = Math.max(0, Math.min(100, Number(val || 0)));
            const w = pct === 0 ? '0%' : `${Math.max(4, pct)}%`;
            return `
                <div class="glow-factor-row">
                    <span class="glow-factor-label">${esc(lbl)}</span>
                    <div class="glow-factor-track">
                        <div class="glow-factor-fill" style="width:${w};background-image:${grad};"></div>
                    </div>
                    <span class="mono" style="width:36px;text-align:right;font-weight:700;">${pct}%</span>
                </div>
            `;
        }).join('');

        const weekColsHtml = days.slice(0, 7).map((d, idx) => {
            const srS = Number(d.sunrise?.score || 0);
            const ssS = Number(d.sunset?.score || 0);
            const hSr = Math.max(4, Math.round((srS / 100) * 56));
            const hSs = Math.max(4, Math.round((ssS / 100) * 56));
            const topColor = ssS >= 85 ? '#ff375f' : (ssS >= 70 ? '#ff6b35' : 'var(--text-sec)');
            const dLbl = idx === 0 ? '今天' : (idx === 1 ? '明天' : `${d.date.slice(8, 10)}日`);
            return `
                <div class="glow-day-col" title="${esc(d.date)} · 朝霞 ${srS}分 / 晚霞 ${ssS}分">
                    <span class="glow-day-val mono" style="color:${topColor};">${ssS}</span>
                    <div class="glow-day-pair">
                        <div class="glow-bar-sr" style="height:${hSr}px;"></div>
                        <div class="glow-bar-ss" style="height:${hSs}px;"></div>
                    </div>
                    <span class="glow-day-lbl mono">${esc(dLbl)}</span>
                </div>
            `;
        }).join('');

        bodyEl.innerHTML = `
            <div class="glow-twin-grid">
                ${buildTwinTile(ss, 'sunset')}
                ${buildTwinTile(sr, 'sunrise')}
            </div>
            <div class="glow-detail-grid">
                <div class="glow-panel-box">
                    <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;">
                        <strong style="font-size:13px;">${isSunset ? '今日晚霞' : '今日朝霞'} · 物理成霞四维归因</strong>
                        <span class="val-sub mono">本地低云 ${Number(fac.low_cloud || 0)}%</span>
                    </div>
                    ${factorsHtml}
                </div>
                <div class="glow-panel-box">
                    <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap;">
                        <strong style="font-size:13px;">未来 7 天出片指数</strong>
                        <span class="val-sub" style="font-size:11px;"><span style="color:#ff9500;font-weight:700;">■朝霞</span> <span style="color:#ff375f;font-weight:700;">■晚霞</span> · 顶部标晚霞分</span>
                    </div>
                    <div class="glow-week-bars">${weekColsHtml}</div>
                </div>
            </div>
        `;

        bodyEl.querySelectorAll('[data-glow-pick]').forEach((tile) => {
            tile.addEventListener('click', () => {
                const nextFocus = tile.dataset.glowPick;
                state.glowFocus = nextFocus;
                const segBtn = document.querySelector(`#glow-focus-seg .segment-btn[data-glow-focus="${nextFocus}"]`);
                if (segBtn) switchSubView('.noop', 'none', segBtn);
                renderGlowCard();
            });
        });
    }

    async function loadGFSMeta(applyFrame = true) {
        try {
            const [meta, health] = await Promise.all([
                fetchJSON('/api/gfs/meta'),
                fetchJSON('/api/health'),
            ]);
            state.gfsMeta = meta;
            state.health = health;
            renderGFSPill();
            renderTimeline();
            renderGFSPage();

            const frames = meta.frames || [];
            if ((applyFrame || !state.hasLoadedInitialFrame) && frames.length > 0 && state.mapEngine) {
                const idx = Math.min(state.activeFrameIdx, frames.length - 1);
                await selectFrame(idx, false);
                state.hasLoadedInitialFrame = true;
            }

            if (meta.syncing && !state.pollTimer) {
                state.pollTimer = setInterval(() => {
                    loadGFSMeta(!state.hasLoadedInitialFrame);
                }, 3000);
            } else if (!meta.syncing && state.pollTimer) {
                clearInterval(state.pollTimer);
                state.pollTimer = null;
            }
        } catch (err) {
            console.error('GFS meta load failed:', err);
        }
    }

    async function loadPresets() {
        try {
            const [presetData, indexData] = await Promise.all([
                fetchJSON('/api/cities/presets'),
                fetchJSON('/api/cities/index').catch(() => ({ rows: [] })),
            ]);
            state.presets = presetData.results || [];
            state.cityIndex = (indexData.rows || []).map((r) => ({
                name: r[0],
                en: r[1] || '',
                admin1: r[2] || '',
                country: r[3] || '',
                lat: r[4],
                lon: r[5],
                _cn: String(r[0] || '').toLowerCase(),
                _en: String(r[1] || '').toLowerCase(),
                _ad: String(r[2] || '').toLowerCase(),
                _co: String(r[3] || '').toLowerCase(),
            }));
            renderPresetStrip();
            registerSpotlightCommands();
        } catch (_) {}
    }

    function searchLocalCitiesInstant(rawQuery, limit = 10) {
        const q = String(rawQuery || '').trim();
        if (!q) return { items: state.presets.slice(0, limit), exact: false, isCoord: false };

        // 0ms 经纬度直解析
        const cm = q.match(/^\s*(-?\d+(?:\.\d+)?)\s*[,，\s]\s*(-?\d+(?:\.\d+)?)\s*$/);
        if (cm) {
            const lat = Number(cm[1]);
            const lon = Number(cm[2]);
            if (lat >= -90 && lat <= 90 && lon >= -180 && lon <= 180) {
                return {
                    items: [{
                        name: `${lat.toFixed(2)}°, ${lon.toFixed(2)}°`,
                        admin1: '自定义坐标',
                        country: '全球定位',
                        lat: Math.round(lat * 10000) / 10000,
                        lon: Math.round(lon * 10000) / 10000,
                    }],
                    exact: true,
                    isCoord: true,
                };
            }
        }

        const qClean = q.replace(/(特别行政区|自治区|市|省|县|区)$/, '');
        const ql = q.toLowerCase();
        const qcl = qClean.toLowerCase();

        const exact = [];
        const prefix = [];
        const partial = [];
        for (let i = 0; i < state.cityIndex.length; i++) {
            const c = state.cityIndex[i];
            if (c._cn === ql || c._en === ql || (qcl && (c._cn === qcl || c._en === qcl))) {
                exact.push(c);
            } else if (c._cn.startsWith(ql) || c._en.startsWith(ql) || (qcl && c._cn.startsWith(qcl))) {
                prefix.push(c);
            } else if (
                c._cn.includes(ql) || c._en.includes(ql) || c._ad.includes(ql) || c._co.includes(ql) ||
                (qcl && (c._cn.includes(qcl) || c._ad.includes(qcl)))
            ) {
                partial.push(c);
            }
        }
        const merged = exact.concat(prefix, partial).slice(0, limit);
        return { items: merged, exact: exact.length > 0, isCoord: false };
    }

    function mergeCitiesDedup(primary, extra, limit = 10) {
        const out = [];
        const seen = new Set();
        const all = (primary || []).concat(extra || []);
        for (const item of all) {
            if (!item || !item.name) continue;
            const key = `${Math.round(Number(item.lat) * 8)},${Math.round(Number(item.lon) * 8)}`;
            if (seen.has(key)) continue;
            seen.add(key);
            out.push(item);
            if (out.length >= limit) break;
        }
        return out;
    }

    // ==================== UNIFIED 0ms-INSTANT + REMOTE-FALLBACK CITY SEARCH ====================
    function attachCitySearch(inputId, dropdownId, clearId, onPickCallback) {
        const input = document.getElementById(inputId);
        const dropdown = document.getElementById(dropdownId);
        const clearBtn = document.getElementById(clearId);
        if (!input || !dropdown) return;

        let debounceId = null;
        let abortCtrl = null;
        let currentItems = [];
        let activeIndex = -1;
        let reqSeq = 0;

        const updateClearBtn = () => {
            if (clearBtn) clearBtn.classList.toggle('visible', input.value.trim().length > 0);
        };

        const renderDropdown = (list, footerHint = '') => {
            currentItems = list || [];
            activeIndex = currentItems.length > 0 ? 0 : -1;

            if (!currentItems.length) {
                const msg = footerHint || '未找到匹配地点，请尝试输入中文名、英文名或经纬度';
                dropdown.innerHTML = `<div style="padding:12px;text-align:center;font-size:12px;color:var(--text-sec);">${esc(msg)}</div>`;
                dropdown.classList.add('open');
                return;
            }

            const rowsHtml = currentItems
                .map((c, i) => {
                    const sub = [c.admin1, c.country].filter(Boolean).join(' · ');
                    return `
                        <button type="button" class="wx-search-item ${i === 0 ? 'active' : ''}" data-idx="${i}">
                            <div>
                                <div class="wx-search-name">${esc(c.name)}</div>
                                <div class="wx-search-sub">${esc(sub)}</div>
                            </div>
                            <span class="wx-search-coord">${Number(c.lat).toFixed(2)}, ${Number(c.lon).toFixed(2)}</span>
                        </button>
                    `;
                })
                .join('');

            const hintHtml = footerHint
                ? `<div style="padding:6px 10px;font-size:11px;color:var(--text-sec);text-align:center;border-top:0.5px solid var(--border-subtle);">${esc(footerHint)}</div>`
                : '';

            dropdown.innerHTML = rowsHtml + hintHtml;

            dropdown.querySelectorAll('.wx-search-item').forEach((itemEl) => {
                itemEl.addEventListener('mousedown', (e) => {
                    e.preventDefault();
                    const c = currentItems[Number(itemEl.dataset.idx)];
                    if (c) pickCity(c);
                });
            });
            dropdown.classList.add('open');
        };

        const highlightItem = () => {
            dropdown.querySelectorAll('.wx-search-item').forEach((el, idx) => {
                el.classList.toggle('active', idx === activeIndex);
                if (idx === activeIndex) el.scrollIntoView({ block: 'nearest' });
            });
        };

        const pickCity = (c) => {
            if (abortCtrl) abortCtrl.abort();
            dropdown.classList.remove('open');
            input.value = onPickCallback ? '' : c.name;
            updateClearBtn();
            input.blur();
            if (typeof onPickCallback === 'function') {
                onPickCallback(c);
            } else {
                selectCity(Number(c.lat), Number(c.lon), c.name);
                showToast(`已切换至 ${c.name}`, { type: 'success', duration: 1600 });
            }
        };

        const queryRemote = async (q, localItems, immediatePick = false) => {
            const mySeq = ++reqSeq;
            if (abortCtrl) abortCtrl.abort();
            abortCtrl = new AbortController();
            try {
                const res = await fetch(
                    `/api/geocode?q=${encodeURIComponent(q)}&count=10&remote=true`,
                    { signal: abortCtrl.signal }
                );
                if (!res.ok) throw new Error(`HTTP ${res.status}`);
                const data = await res.json();
                if (mySeq !== reqSeq) return;
                const merged = mergeCitiesDedup(localItems, data.results || [], 10);
                if (immediatePick) {
                    if (merged.length > 0) pickCity(merged[0]);
                    else {
                        renderDropdown([]);
                        showToast(`未找到地点「${q}」`, { type: 'warning' });
                    }
                    return;
                }
                renderDropdown(merged, '');
            } catch (err) {
                if (err && err.name === 'AbortError') return;
                if (mySeq === reqSeq) {
                    renderDropdown(localItems, localItems.length ? '' : '在线检索暂不可用');
                }
            }
        };

        const handleQueryChange = (q) => {
            clearTimeout(debounceId);
            if (abortCtrl) abortCtrl.abort();

            // 1. 0ms 本地瞬间出结果（427 城 + 经纬度）
            const local = searchLocalCitiesInstant(q, 10);
            if (!q || local.isCoord) {
                renderDropdown(local.items, '');
                return;
            }

            const needRemote = !local.exact && local.items.length < 3;
            renderDropdown(local.items, needRemote ? (local.items.length ? '正在补全更多区县…' : '正在联网检索全球区县…') : '');

            // 2. 仅当本地未精确命中且不足 3 条时，才异步拉取全球区县/乡镇补全
            if (needRemote) {
                debounceId = setTimeout(() => queryRemote(q, local.items, false), 260);
            }
        };

        input.addEventListener('focus', () => {
            updateClearBtn();
            handleQueryChange(input.value.trim());
        });

        input.addEventListener('input', () => {
            updateClearBtn();
            handleQueryChange(input.value.trim());
        });

        input.addEventListener('keydown', (e) => {
            if (e.isComposing) return;
            if (e.key === 'ArrowDown') {
                e.preventDefault();
                if (currentItems.length) {
                    activeIndex = (activeIndex + 1) % currentItems.length;
                    highlightItem();
                }
            } else if (e.key === 'ArrowUp') {
                e.preventDefault();
                if (currentItems.length) {
                    activeIndex = (activeIndex - 1 + currentItems.length) % currentItems.length;
                    highlightItem();
                }
            } else if (e.key === 'Enter') {
                e.preventDefault();
                clearTimeout(debounceId);
                if (dropdown.classList.contains('open') && activeIndex >= 0 && currentItems[activeIndex]) {
                    pickCity(currentItems[activeIndex]);
                } else {
                    const q = input.value.trim();
                    if (!q) return;
                    const local = searchLocalCitiesInstant(q, 10);
                    if (local.items.length > 0) {
                        pickCity(local.items[0]);
                    } else {
                        renderDropdown([], '正在联网检索…');
                        queryRemote(q, [], true);
                    }
                }
            } else if (e.key === 'Escape') {
                if (abortCtrl) abortCtrl.abort();
                dropdown.classList.remove('open');
                input.blur();
            }
        });

        if (clearBtn) {
            clearBtn.addEventListener('mousedown', (e) => {
                e.preventDefault();
                input.value = '';
                updateClearBtn();
                input.focus();
                handleQueryChange('');
            });
        }

        document.addEventListener('click', (e) => {
            if (!e.target.closest(`#${inputId}`) && !e.target.closest(`#${dropdownId}`) && !e.target.closest(`#${clearId}`)) {
                dropdown.classList.remove('open');
            }
        });
    }

    // ==================== RENDERERS ====================
    function renderGFSPill() {
        const meta = state.gfsMeta;
        const dot = document.getElementById('map-gfs-dot');
        const txt = document.getElementById('map-gfs-run');
        const badge = document.getElementById('header-badge-text');
        if (!meta) return;

        const readyCount = (meta.frames || []).length;
        const totalCount = (meta.target_hours || []).length || 9;
        if (dot && txt) {
            if (meta.syncing) {
                dot.style.background = 'var(--warning)';
                txt.textContent = meta.run_id ? `GFS ${meta.run_id} (${readyCount}/${totalCount})` : 'GFS 同步中…';
            } else if (readyCount > 0) {
                dot.style.background = 'var(--success)';
                txt.textContent = `GFS ${meta.run_id} · ${readyCount}帧`;
            } else {
                dot.style.background = 'var(--danger)';
                txt.textContent = 'GFS 待同步';
            }
        }
        if (badge) {
            badge.textContent = `GFS ${meta.run_id || 'LIVE'} · ${state.location.name}`;
        }
    }

    function renderLegend() {
        const info = window.GFS_LAYER_META[state.activeLayer];
        const bins = window.GFS_DISCRETE_BINS?.[state.activeLayer];
        const stepsEl = document.getElementById('legend-steps');
        if (!info || !bins || !stepsEl) return;

        let unit = info.unit;
        if (state.activeLayer === 'temp') unit = `°${state.prefs.tempUnit}`;
        else if (state.activeLayer === 'wind') unit = state.prefs.windUnit === 'kmh' ? 'km/h' : state.prefs.windUnit === 'kt' ? 'kt' : 'm/s';

        document.getElementById('legend-name').textContent = `${info.label} (${unit})`;

        // 跳过全透明的 0 档，呈现 Meteologix 同款离散阶梯色块格
        const visibleBins = bins.filter((b) => b[1][3] > 0);
        const stepEvery = visibleBins.length > 13 ? 2 : 1;

        stepsEl.innerHTML = visibleBins
            .map(([th, rgba], idx) => {
                let dispVal = th;
                if (state.activeLayer === 'temp' && state.prefs.tempUnit === 'F') {
                    dispVal = Math.round((th * 9) / 5 + 32);
                } else if (state.activeLayer === 'wind') {
                    const mult = state.prefs.windUnit === 'kmh' ? 3.6 : state.prefs.windUnit === 'kt' ? 1.94384 : 1;
                    dispVal = Math.round(th * mult);
                }
                const showTick = idx % stepEvery === 0 || idx === visibleBins.length - 1;
                const bg = `rgba(${rgba[0]},${rgba[1]},${rgba[2]},${(rgba[3] / 255).toFixed(2)})`;
                return `
                    <div class="wx-legend-cell">
                        <div class="wx-legend-swatch" style="background:${bg};"></div>
                        <span class="wx-legend-tick">${showTick ? esc(String(dispVal)) : ''}</span>
                    </div>
                `;
            })
            .join('');
    }

    function renderTimeline() {
        const frames = state.gfsMeta?.frames || [];
        const slider = document.getElementById('timeline-slider');
        const ticksEl = document.getElementById('timeline-ticks');

        slider.max = Math.max(0, frames.length - 1);
        slider.value = Math.min(state.activeFrameIdx, Math.max(0, frames.length - 1));

        if (!frames.length) {
            document.getElementById('timeline-label').textContent = '等待首帧纹理…';
            ticksEl.innerHTML = '';
            return;
        }

        ticksEl.innerHTML = frames.map((f) => `<span>+${f.fh}h</span>`).join('');
        updateTimelineLabel();
    }

    function updateTimelineLabel() {
        const frames = state.gfsMeta?.frames || [];
        const f = frames[state.activeFrameIdx];
        if (!f) return;
        const label = document.getElementById('timeline-label');
        const fhStr = f.fh === 0 ? '+00h 实况' : `+${String(f.fh).padStart(2, '0')}h`;
        label.textContent = `${fhStr} · ${fmtLocalTime(f.valid_iso)}`;
        const peekTime = document.getElementById('drawer-peek-time');
        if (peekTime) peekTime.textContent = fhStr;
    }

    async function selectFrame(idx, notify = false) {
        const frames = state.gfsMeta?.frames || [];
        if (!frames.length || idx < 0 || idx >= frames.length) return;
        state.activeFrameIdx = idx;
        document.getElementById('timeline-slider').value = String(idx);
        updateTimelineLabel();

        if (state.mapEngine) {
            try {
                await state.mapEngine.setFrame(frames[idx], state.gfsMeta.ranges);
                if (notify) {
                    showToast(`已切换至 GFS +${frames[idx].fh}h 预报场`, { type: 'info', duration: 1800 });
                }
            } catch (err) {
                showToast(err.message, { type: 'danger' });
            }
        }
    }

    function renderPointCard() {
        const w = state.weather;
        if (!w) return;
        const cur = w.current || {};
        const aqi = w.aqi || {};
        const today = (w.daily || [])[0] || {};

        document.getElementById('card-city-name').textContent = w.location_name;
        document.getElementById('card-temp').textContent = fmtTemp(cur.temp);
        const miniTemp = document.getElementById('card-temp-mini');
        if (miniTemp) miniTemp.textContent = fmtTemp(cur.temp);
        const peekCity = document.getElementById('drawer-peek-city');
        const peekTemp = document.getElementById('drawer-peek-temp');
        if (peekCity) peekCity.textContent = w.location_name;
        if (peekTemp) peekTemp.textContent = fmtTemp(cur.temp);
        document.getElementById('card-cond').textContent = cur.weather_text || '--';
        document.getElementById('card-hilo').textContent =
            `体感 ${fmtTempInt(cur.apparent_temp)} · ${fmtTempInt(today.temp_min)} / ${fmtTempInt(today.temp_max)}`;

        document.getElementById('card-wind').textContent =
            `${fmtWind(cur.wind_speed)} ${fmtWindDir(cur.wind_dir)}`;

        const precipVal = Number(cur.precip || 0);
        const snowDepth = Number(cur.snow_depth_cm || 0);
        const snowFall = Number(cur.snowfall || 0);
        const psText = snowFall > 0
            ? `❄ ${snowFall.toFixed(1)}cm · 积${snowDepth.toFixed(0)}cm`
            : snowDepth > 0.1
                ? `${precipVal.toFixed(1)}mm · 积雪${snowDepth.toFixed(0)}cm`
                : `${precipVal.toFixed(1)} mm · 湿${cur.humidity ?? '--'}%`;
        document.getElementById('card-precip-snow').textContent = psText;

        document.getElementById('card-pressure').textContent =
            cur.pressure_msl != null ? `${cur.pressure_msl.toFixed(0)} hPa` : '--';

        const aqiEl = document.getElementById('card-aqi');
        aqiEl.textContent = aqi.us_aqi != null ? `${Math.round(aqi.us_aqi)} · ${aqi.level}` : '--';
        aqiEl.style.color = `var(--${aqi.tone === 'neutral' ? 'text' : aqi.tone})`;

        const tag = document.getElementById('card-cache-tag');
        if (w.meta?.cache_hit) {
            tag.className = 'tag success';
            tag.textContent = '缓存命中';
        } else {
            tag.className = 'tag accent';
            tag.textContent = `${w.meta?.upstream_ms ?? '--'} ms`;
        }

        document.getElementById('card-updated').textContent =
            cur.time ? `更新 ${cur.time.replace('T', ' ')}` : '--';

        renderMiniSparkline();
        renderGFSPill();
        syncSubButtons();
    }

    function renderMiniSparkline() {
        const canvas = document.getElementById('mini-spark-canvas');
        const hourly = (state.weather?.hourly || []).slice(0, 24);
        if (!canvas || hourly.length < 2) return;

        const temps = hourly.map((h) => Number(h.temp ?? 0));
        const minT = Math.min(...temps);
        const maxT = Math.max(...temps);
        document.getElementById('card-spark-range').textContent =
            `${fmtTempInt(minT)} ~ ${fmtTempInt(maxT)}`;

        const dpr = Math.min(window.devicePixelRatio || 1, 2);
        const rect = canvas.getBoundingClientRect();
        const w = rect.width || 256;
        const h = rect.height || 46;
        canvas.width = Math.round(w * dpr);
        canvas.height = Math.round(h * dpr);
        const ctx = canvas.getContext('2d');
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        ctx.clearRect(0, 0, w, h);

        const accent = getComputedStyle(document.documentElement).getPropertyValue('--accent').trim() || '#007aff';
        const padX = 4;
        const padY = 6;
        const span = maxT - minT || 1;

        const pts = temps.map((v, i) => [
            padX + (i / (temps.length - 1)) * (w - padX * 2),
            h - padY - ((v - minT) / span) * (h - padY * 2),
        ]);

        const grad = ctx.createLinearGradient(0, 0, 0, h);
        grad.addColorStop(0, isDarkNow() ? 'rgba(10,132,255,0.34)' : 'rgba(0,122,255,0.24)');
        grad.addColorStop(1, 'rgba(0,122,255,0.0)');

        ctx.beginPath();
        ctx.moveTo(pts[0][0], h);
        pts.forEach(([x, y]) => ctx.lineTo(x, y));
        ctx.lineTo(pts[pts.length - 1][0], h);
        ctx.closePath();
        ctx.fillStyle = grad;
        ctx.fill();

        ctx.beginPath();
        pts.forEach(([x, y], i) => (i === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y)));
        ctx.strokeStyle = accent;
        ctx.lineWidth = 2;
        ctx.lineJoin = 'round';
        ctx.stroke();
    }

    function renderForecastPage() {
        const w = state.weather;
        if (!w) return;
        const cur = w.current || {};
        const aqi = w.aqi || {};
        const today = (w.daily || [])[0] || {};

        document.getElementById('kpi-loc-label').textContent = `● ${w.location_name} · ${cur.weather_text || ''}`;
        document.getElementById('kpi-temp').textContent = fmtTemp(cur.temp);
        document.getElementById('kpi-temp-sub').textContent =
            `体感 ${fmtTemp(cur.apparent_temp)} · 露点 ${fmtTemp(cur.dew_point)}`;

        document.getElementById('kpi-wind').textContent = fmtWind(cur.wind_speed);
        document.getElementById('kpi-wind-sub').textContent =
            `阵风 ${fmtWind(cur.wind_gusts)} · ${fmtWindDir(cur.wind_dir)}风 (${cur.wind_dir ?? '--'}°)`;

        const snowSum = Number(today.snowfall_sum || 0);
        const precipSum = Number(today.precip_sum || 0);
        const snowDepth = Number(cur.snow_depth_cm || 0);
        document.getElementById('kpi-snow').textContent =
            snowSum > 0.05 ? `❄ ${snowSum.toFixed(1)} cm` : `${precipSum.toFixed(1)} mm`;
        document.getElementById('kpi-snow-sub').textContent =
            `积雪 ${snowDepth.toFixed(1)} cm · 海压 ${cur.pressure_msl != null ? cur.pressure_msl.toFixed(0) : '--'} hPa`;

        const toneVar = `var(--${aqi.tone === 'neutral' ? 'text' : aqi.tone})`;
        document.getElementById('kpi-aqi-head').style.color = toneVar;
        document.getElementById('kpi-aqi').style.color = toneVar;
        document.getElementById('kpi-aqi').textContent =
            aqi.us_aqi != null ? `${Math.round(aqi.us_aqi)} ${aqi.level}` : '--';
        document.getElementById('kpi-aqi-sub').textContent =
            `PM2.5 ${aqi.pm2_5 ?? '--'} · 湿度 ${cur.humidity ?? '--'}%`;

        document.getElementById('daily-tz-tag').textContent =
            `${w.timezone || 'UTC'} · ${w.elevation ?? 0}m`;

        renderHourlyChart();
        renderDailyList();
        renderAQIDetails();
    }

    function renderHourlyChart() {
        const canvas = document.getElementById('hourly-chart-canvas');
        const hourly = (state.weather?.hourly || []).slice(0, 48);
        if (!canvas || hourly.length < 2) return;

        const rect = canvas.getBoundingClientRect();
        if (rect.width < 10) return;

        const dpr = Math.min(window.devicePixelRatio || 1, 2);
        const w = rect.width;
        const h = rect.height || 236;
        canvas.width = Math.round(w * dpr);
        canvas.height = Math.round(h * dpr);
        const ctx = canvas.getContext('2d');
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        ctx.clearRect(0, 0, w, h);

        const styles = getComputedStyle(document.documentElement);
        const textSec = styles.getPropertyValue('--text-sec').trim() || '#8e8e93';
        const borderSubtle = styles.getPropertyValue('--border-subtle').trim() || 'rgba(120,120,128,0.12)';

        let colorToken = '--accent';
        let values = [];
        let unit = '°C';

        if (state.hourlyMetric === 'temp') {
            colorToken = '--accent';
            unit = state.prefs.tempUnit === 'F' ? '°F' : '°C';
            values = hourly.map((item) => {
                const c = Number(item.temp ?? 0);
                return state.prefs.tempUnit === 'F' ? (c * 9) / 5 + 32 : c;
            });
        } else if (state.hourlyMetric === 'precip') {
            colorToken = '--teal';
            unit = '%';
            values = hourly.map((item) => Number(item.precip_prob ?? 0));
        } else if (state.hourlyMetric === 'snow') {
            colorToken = '--purple';
            unit = 'cm';
            values = hourly.map((item) => Number(item.snowfall ?? 0));
        } else if (state.hourlyMetric === 'wind') {
            colorToken = '--warning';
            unit = state.prefs.windUnit === 'kmh' ? 'km/h' : state.prefs.windUnit === 'kt' ? 'kt' : 'm/s';
            values = hourly.map((item) => {
                const ms = Number(item.wind_speed ?? 0);
                if (state.prefs.windUnit === 'kmh') return ms * 3.6;
                if (state.prefs.windUnit === 'kt') return ms * 1.94384;
                return ms;
            });
        } else {
            colorToken = '--indigo';
            unit = 'hPa';
            values = hourly.map((item) => Number(item.pressure ?? 1013));
        }

        const lineColor = styles.getPropertyValue(colorToken).trim() || '#007aff';
        const padL = 44;
        const padR = 16;
        const padT = 18;
        const padB = 30;
        const plotW = w - padL - padR;
        const plotH = h - padT - padB;

        let minV = Math.min(...values);
        let maxV = Math.max(...values);
        if (state.hourlyMetric === 'precip') {
            minV = 0;
            maxV = Math.max(100, maxV);
        } else if (state.hourlyMetric === 'snow') {
            minV = 0;
            maxV = Math.max(2, maxV * 1.2);
        } else if (maxV - minV < 1) {
            minV -= 1;
            maxV += 1;
        }
        const span = maxV - minV;

        ctx.font = '600 11px ui-monospace, SFMono-Regular, Menlo, monospace';
        ctx.fillStyle = textSec;
        ctx.strokeStyle = borderSubtle;
        ctx.lineWidth = 1;

        for (let g = 0; g <= 4; g++) {
            const y = padT + (g / 4) * plotH;
            const v = maxV - (g / 4) * span;
            ctx.beginPath();
            ctx.moveTo(padL, y);
            ctx.lineTo(w - padR, y);
            ctx.stroke();
            ctx.textAlign = 'right';
            ctx.fillText(v.toFixed(state.hourlyMetric === 'pressure' ? 0 : 1), padL - 8, y + 4);
        }

        const pts = values.map((v, i) => [
            padL + (i / (values.length - 1)) * plotW,
            padT + (1 - (v - minV) / span) * plotH,
        ]);

        const grad = ctx.createLinearGradient(0, padT, 0, padT + plotH);
        grad.addColorStop(0, `${lineColor}44`);
        grad.addColorStop(1, `${lineColor}00`);

        ctx.beginPath();
        ctx.moveTo(pts[0][0], padT + plotH);
        pts.forEach(([x, y]) => ctx.lineTo(x, y));
        ctx.lineTo(pts[pts.length - 1][0], padT + plotH);
        ctx.closePath();
        ctx.fillStyle = grad;
        ctx.fill();

        ctx.beginPath();
        pts.forEach(([x, y], i) => (i === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y)));
        ctx.strokeStyle = lineColor;
        ctx.lineWidth = 2.4;
        ctx.lineJoin = 'round';
        ctx.stroke();

        // X 轴每 6 小时标注，跨天 00:00 标注月-日，彻底区分今明后天
        ctx.fillStyle = textSec;
        ctx.textAlign = 'center';
        let lastDate = '';
        for (let i = 0; i < hourly.length; i += 6) {
            const x = pts[i][0];
            const raw = hourly[i].time || '';
            const dayPart = raw.slice(5, 10);
            const hmPart = raw.slice(11, 16);
            const label = dayPart !== lastDate ? `${dayPart} ${hmPart}` : hmPart;
            lastDate = dayPart;
            ctx.fillText(label, x, h - 8);
        }

        const maxVal = Math.max(...values);
        const maxIdx = values.indexOf(maxVal);
        if (maxIdx >= 0) {
            const [px, py] = pts[maxIdx];
            ctx.beginPath();
            ctx.arc(px, py, 4, 0, Math.PI * 2);
            ctx.fillStyle = lineColor;
            ctx.fill();
            ctx.textAlign = px > w - 85 ? 'right' : 'left';
            ctx.fillText(`${maxVal.toFixed(1)} ${unit}`, px + (px > w - 85 ? -8 : 8), Math.max(padT + 10, py - 6));
        }
    }

    function renderDailyList() {
        const listEl = document.getElementById('daily-forecast-list');
        const daily = state.weather?.daily || [];
        if (!daily.length) {
            listEl.innerHTML = '<div class="empty-state"><div class="empty-state-title">暂无预报数据</div></div>';
            return;
        }

        const allMins = daily.map((d) => Number(d.temp_min ?? 0));
        const allMaxs = daily.map((d) => Number(d.temp_max ?? 0));
        const globalMin = Math.min(...allMins);
        const globalMax = Math.max(...allMaxs);
        const span = globalMax - globalMin || 1;

        listEl.innerHTML = daily
            .map((d, idx) => {
                const leftPct = ((Number(d.temp_min ?? globalMin) - globalMin) / span) * 100;
                const widthPct = Math.max(8, ((Number(d.temp_max ?? globalMax) - Number(d.temp_min ?? globalMin)) / span) * 100);
                const snowSum = Number(d.snowfall_sum || 0);
                let precipBadge = `<span style="color:var(--text-ter);font-size:11px;">--</span>`;
                if (snowSum >= 0.1) {
                    precipBadge = `<span class="tag purple">❄${snowSum.toFixed(1)}cm</span>`;
                } else if (d.precip_prob_max != null && d.precip_prob_max >= 15) {
                    precipBadge = `<span class="tag accent">${Math.round(d.precip_prob_max)}%</span>`;
                }
                return `
                    <div class="wx-daily-row">
                        <div style="font-weight:600;font-size:13px;">${esc(fmtWeekday(d.date, idx))}</div>
                        <div class="wx-cond-cell">${weatherSvg(d.weather_icon)}<span>${esc(d.weather_text)}</span></div>
                        <div>${precipBadge}</div>
                        <div class="wx-temp-bar-track">
                            <div class="wx-temp-bar-fill" style="left:${leftPct.toFixed(1)}%;width:${widthPct.toFixed(1)}%;"></div>
                        </div>
                        <div class="mono" style="text-align:right;color:var(--text-sec);font-size:13px;">${fmtTempInt(d.temp_min)}</div>
                        <div class="mono" style="text-align:right;font-weight:700;font-size:13px;">${fmtTempInt(d.temp_max)}</div>
                        <div class="wx-daily-wind mono" style="text-align:right;font-size:11px;color:var(--text-sec);">${fmtWind(d.wind_max)}</div>
                    </div>
                `;
            })
            .join('');
    }

    function renderAQIDetails() {
        const grid = document.getElementById('aqi-detail-grid');
        const aqi = state.weather?.aqi || {};
        const cur = state.weather?.current || {};
        const today = (state.weather?.daily || [])[0] || {};

        const badge = document.getElementById('aqi-badge-tag');
        badge.className = `tag ${aqi.tone || 'neutral'}`;
        badge.textContent = aqi.us_aqi != null ? `US AQI ${Math.round(aqi.us_aqi)} · ${aqi.level}` : 'AQI --';

        const cards = [
            { label: '当前积雪深度', value: `${Number(cur.snow_depth_cm || 0).toFixed(1)}`, unit: 'cm', color: 'var(--teal)' },
            { label: '今日累计降雪', value: `${Number(today.snowfall_sum || 0).toFixed(1)}`, unit: 'cm', color: 'var(--purple)' },
            { label: 'PM2.5', value: aqi.pm2_5 != null ? `${aqi.pm2_5.toFixed(1)}` : '--', unit: 'μg/m³', color: 'var(--accent)' },
            { label: 'PM10', value: aqi.pm10 != null ? `${aqi.pm10.toFixed(1)}` : '--', unit: 'μg/m³', color: 'var(--teal)' },
            { label: '臭氧 O₃', value: aqi.o3 != null ? `${aqi.o3.toFixed(1)}` : '--', unit: 'μg/m³', color: 'var(--indigo)' },
            { label: '紫外线峰值', value: today.uv_max != null ? `${today.uv_max.toFixed(1)}` : '--', unit: 'UVI', color: 'var(--warning)' },
            { label: '今日日出', value: today.sunrise ? today.sunrise.slice(11, 16) : '--', unit: 'LOCAL', color: 'var(--warning)' },
            { label: '今日日落', value: today.sunset ? today.sunset.slice(11, 16) : '--', unit: 'LOCAL', color: 'var(--pink)' },
        ];

        grid.innerHTML = cards
            .map(
                (c) => `
                <div class="wx-mini-cell" style="padding:12px;">
                    <div class="wx-mini-k">${esc(c.label)}</div>
                    <div class="wx-mini-v mono" style="font-size:20px;color:${c.color};margin-top:4px;">
                        ${esc(c.value)} <span style="font-size:11px;font-weight:600;color:var(--text-sec);">${esc(c.unit)}</span>
                    </div>
                </div>
            `
            )
            .join('');
    }

    function renderPresetStrip() {
        const el = document.getElementById('preset-city-strip');
        if (!el) return;
        el.innerHTML = state.presets
            .map(
                (c, i) => `
                <button type="button" class="pill-btn ${state.location.name === c.name ? 'accent' : ''}" data-preset-idx="${i}">
                    ${esc(c.name)}
                </button>
            `
            )
            .join('');
        el.querySelectorAll('[data-preset-idx]').forEach((btn) => {
            btn.addEventListener('click', () => {
                const c = state.presets[Number(btn.dataset.presetIdx)];
                if (c) selectCity(Number(c.lat), Number(c.lon), c.name);
            });
        });
    }

    function renderGFSPage() {
        const meta = state.gfsMeta;
        const health = state.health;
        if (!meta) return;

        const frames = meta.frames || [];
        const targetLen = (meta.target_hours || []).length || 9;
        const m = meta.metrics || {};

        document.getElementById('gfs-kpi-run').textContent = meta.run_id || '待同步';
        document.getElementById('gfs-kpi-frames').textContent = `${frames.length} / ${targetLen} 帧 · 耗时 ${m.sync_duration_s ?? 0}s`;

        document.getElementById('gfs-kpi-slice-ratio').textContent = `${m.slice_compression_ratio || 0}×`;
        document.getElementById('gfs-kpi-slice-size').textContent =
            `${fmtBytes(m.total_sliced_bytes)} / ${m.estimated_full_grib_mb || 0} MB`;

        document.getElementById('gfs-kpi-tex-ratio').textContent = `${m.texture_compression_ratio || 0}×`;
        document.getElementById('gfs-kpi-tex-size').textContent = `全套 RGB 纹理 ${fmtBytes(m.total_texture_bytes)}`;

        const wc = health?.weather_cache || {};
        document.getElementById('gfs-kpi-hitrate').textContent = `${wc.hit_rate ?? 0}%`;
        document.getElementById('gfs-kpi-cache-count').textContent = `${wc.size ?? 0} 个 0.1° 网格`;

        const stateEl = document.getElementById('gfs-sync-state');
        if (meta.syncing) {
            stateEl.className = 'tag warning';
            stateEl.textContent = '● 同步中…';
        } else if (meta.last_error) {
            stateEl.className = 'tag danger';
            stateEl.textContent = '异常';
        } else {
            stateEl.className = 'tag success';
            stateEl.textContent = '● 已就绪';
        }

        const tbody = document.getElementById('gfs-frames-tbody');
        if (!frames.length) {
            tbody.innerHTML = '<tr><td colspan="6" class="table-empty">正在从 AWS NOAA GFS 拉取首帧切片…</td></tr>';
            return;
        }

        tbody.innerHTML = frames
            .map((f, idx) => {
                const st = f.stats || {};
                const texBytes = (f.wind_temp_bytes || 0) + (f.precip_press_bytes || 0) + (f.snow_bytes || 0);
                return `
                    <tr>
                        <td><span class="tag ${idx === state.activeFrameIdx ? 'accent' : 'neutral'} mono">+${String(f.fh).padStart(2, '0')}h</span></td>
                        <td class="mono tabular">${esc(f.valid_iso || '--')}</td>
                        <td class="col-right mono tabular">${fmtBytes(f.sliced_bytes)}</td>
                        <td class="col-right mono tabular">${fmtBytes(texBytes)}</td>
                        <td class="mono tabular" style="font-size:12px;">
                            ${st.t2m_min}°~${st.t2m_max}°C · ${st.wspd_max} m/s · ${st.prmsl_min}~${st.prmsl_max} hPa · 雪深 ${st.snod_max ?? 0}cm
                        </td>
                        <td class="col-right">
                            <button type="button" class="action-btn" data-gfs-jump="${idx}">在地图查看</button>
                        </td>
                    </tr>
                `;
            })
            .join('');

        tbody.querySelectorAll('[data-gfs-jump]').forEach((btn) => {
            btn.addEventListener('click', async () => {
                const idx = Number(btn.dataset.gfsJump);
                switchPage('p-map', '气象地图');
                await selectFrame(idx, true);
            });
        });
    }

    // ==================== CONTROLS ====================
    function setupControls() {
        document.querySelectorAll('#layer-segmented .segment-btn').forEach((btn) => {
            btn.addEventListener('click', () => {
                switchSubView('.noop', 'none', btn);
                state.activeLayer = btn.dataset.layer;
                renderLegend();
                if (state.mapEngine) state.mapEngine.setLayer(state.activeLayer);
            });
        });

        const btnContour = document.getElementById('btn-toggle-contour');
        btnContour?.addEventListener('click', () => {
            const next = !state.mapEngine.contourMode;
            state.mapEngine.setContourMode(next);
            btnContour.classList.toggle('accent', next);
        });

        const btnCnLabels = document.getElementById('btn-toggle-cnlabels');
        btnCnLabels?.addEventListener('click', () => {
            const next = !state.mapEngine.cnLabelsEnabled;
            state.mapEngine.setCnLabelsEnabled(next);
            btnCnLabels.classList.toggle('accent', next);
        });

        const btnParticles = document.getElementById('btn-toggle-particles');
        btnParticles.addEventListener('click', () => {
            const next = !state.mapEngine.particlesEnabled;
            state.mapEngine.setParticlesEnabled(next);
            btnParticles.classList.toggle('accent', next);
        });

        const btnLabels = document.getElementById('btn-toggle-labels');
        btnLabels.addEventListener('click', () => {
            const next = !state.mapEngine.labelsEnabled;
            state.mapEngine.setLabelsEnabled(next);
            btnLabels.classList.toggle('accent', next);
        });

        const card = document.getElementById('wx-point-card');
        document.getElementById('btn-collapse-card').addEventListener('click', () => {
            card.classList.toggle('collapsed');
            if (!card.classList.contains('collapsed')) {
                requestAnimationFrame(() => renderMiniSparkline());
            }
        });

        setupBottomDrawerGesture();

        document.getElementById('btn-locate-me').addEventListener('click', () => {
            locateUser({ silent: false, force: true });
        });

        const slider = document.getElementById('timeline-slider');
        slider.addEventListener('input', () => {
            stopPlayback();
            selectFrame(Number(slider.value), false);
        });

        document.getElementById('btn-timeline-play').addEventListener('click', () => {
            if (state.playing) stopPlayback();
            else startPlayback();
        });

        document.querySelectorAll('#hourly-metric-seg .segment-btn').forEach((btn) => {
            btn.addEventListener('click', () => {
                switchSubView('.noop', 'none', btn);
                state.hourlyMetric = btn.dataset.metric;
                renderHourlyChart();
            });
        });

        document.querySelectorAll('#glow-focus-seg .segment-btn').forEach((btn) => {
            btn.addEventListener('click', () => {
                switchSubView('.noop', 'none', btn);
                state.glowFocus = btn.dataset.glowFocus || 'sunset';
                renderGlowCard();
            });
        });

        document.getElementById('btn-glow-push')?.addEventListener('click', async () => {
            const loc = state.location;
            showToast(`正在推送 ${loc.name} 朝晚霞预报卡至 Poster…`, { type: 'info', duration: 2200 });
            try {
                const res = await fetchJSON('/api/poster/push', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ kind: 'glow', city_name: loc.name, lat: loc.lat, lon: loc.lon }),
                });
                loadPosterConfig();
                showToast(`已推送 ${loc.name} 朝晚霞卡（${res.succeeded}/${res.sent} 成功）`, {
                    type: res.ok ? 'success' : 'warning',
                });
            } catch (err) {
                showToast(err.message || '推送失败，请先在偏好设置配置 Poster', { type: 'danger', duration: 3500 });
            }
        });

        document.getElementById('btn-refresh-point').addEventListener('click', async () => {
            await loadPointWeather(state.location.lat, state.location.lon, state.location.name, true);
            await loadGFSMeta(false);
            showToast('数据已刷新', { type: 'success' });
        });

        document.getElementById('btn-gfs-sync').addEventListener('click', () => triggerSync(false));
        document.getElementById('btn-gfs-force').addEventListener('click', () => triggerSync(true));

        // 地图页 + 城市实况页 + 城市订阅页三端智能搜索
        attachCitySearch('map-search-input', 'map-search-dropdown', 'map-search-clear');
        attachCitySearch('forecast-search-input', 'forecast-search-dropdown', 'forecast-search-clear');
        attachCitySearch('sub-search-input', 'sub-search-dropdown', 'sub-search-clear', (city) => {
            subscribeCity(city);
        });

        // 地图悬浮卡与实况页一键订阅按钮
        const toggleCurrentSub = async () => {
            const loc = state.location;
            const id = makeSubId(loc.lat, loc.lon);
            if (state.subs.some((s) => s.id === id)) {
                await unsubscribeCity(id);
            } else {
                await subscribeCity({ name: loc.name, lat: loc.lat, lon: loc.lon, admin1: '', country: '' });
            }
        };
        document.getElementById('btn-card-sub')?.addEventListener('click', toggleCurrentSub);
        document.getElementById('btn-forecast-sub')?.addEventListener('click', toggleCurrentSub);

        setupSubscriptionControls();
        setupPreferencesUI();
    }

    // ==================== BOTTOM DRAWER SWIPE UP / SWIPE DOWN TO HIDE ====================
    function setupBottomDrawerGesture() {
        const drawer = document.getElementById('wx-bottom-drawer');
        const handle = document.getElementById('wx-drawer-handle');
        const content = document.getElementById('wx-drawer-content');
        if (!drawer || !handle) return;

        const setDrawerState = (open) => {
            drawer.dataset.state = open ? 'open' : 'hidden';
            drawer.style.transform = '';
            if (open) {
                requestAnimationFrame(() => renderMiniSparkline());
            }
        };

        let startY = 0;
        let lastDy = 0;
        let dragging = false;
        let moved = false;

        const onStart = (clientY, target) => {
            // 不拦截滑块拖动或按钮点击
            if (target && target.closest && target.closest('input[type="range"], button, a')) return;
            startY = clientY;
            lastDy = 0;
            dragging = true;
            moved = false;
            drawer.classList.add('dragging');
        };

        const onMove = (clientY) => {
            if (!dragging) return;
            const dy = clientY - startY;
            if (Math.abs(dy) > 6) moved = true;
            lastDy = dy;
            const isOpen = drawer.dataset.state !== 'hidden';
            if (isOpen && dy > 0) {
                drawer.style.transform = `translate(-50%, ${Math.min(dy, 180)}px)`;
            } else if (!isOpen && dy < 0) {
                drawer.style.transform = `translate(-50%, ${Math.max(dy, -120)}px)`;
            }
        };

        const onEnd = () => {
            if (!dragging) return;
            dragging = false;
            drawer.classList.remove('dragging');
            drawer.style.transform = '';
            const isOpen = drawer.dataset.state !== 'hidden';
            if (isOpen && lastDy > 28) {
                setDrawerState(false);
            } else if (!isOpen && lastDy < -24) {
                setDrawerState(true);
            }
        };

        // 手柄与整个卡片区均支持触摸上拉/下拉
        handle.addEventListener('pointerdown', (e) => {
            onStart(e.clientY, e.target);
            try { handle.setPointerCapture(e.pointerId); } catch (_) {}
        });
        handle.addEventListener('pointermove', (e) => onMove(e.clientY));
        handle.addEventListener('pointerup', () => onEnd());
        handle.addEventListener('pointercancel', () => onEnd());

        handle.addEventListener('click', () => {
            if (moved) return;
            setDrawerState(drawer.dataset.state === 'hidden');
        });

        handle.addEventListener('keydown', (e) => {
            if (e.key === 'Enter' || e.key === ' ') {
                e.preventDefault();
                setDrawerState(drawer.dataset.state === 'hidden');
            }
        });

        // 在内容区（如点位卡头部、时间轴空白处）也支持直接下拉收起
        if (content) {
            content.addEventListener('touchstart', (e) => {
                if (content.scrollTop > 0) return;
                if (e.touches.length === 1) onStart(e.touches[0].clientY, e.target);
            }, { passive: true });
            content.addEventListener('touchmove', (e) => {
                if (e.touches.length === 1) onMove(e.touches[0].clientY);
            }, { passive: true });
            content.addEventListener('touchend', () => onEnd());
        }
    }

    // ==================== SUBSCRIPTIONS ENGINE ====================
    function saveSubsLocal() {
        try {
            localStorage.setItem(SUBS_LOCAL_KEY, JSON.stringify(state.subs));
        } catch (_) {}
    }

    async function loadSubscriptions() {
        let items = [];
        try {
            const res = await fetchJSON('/api/subscriptions');
            items = res.items || [];
        } catch (_) {
            try {
                items = JSON.parse(localStorage.getItem(SUBS_LOCAL_KEY) || '[]');
            } catch (__) {
                items = [];
            }
        }
        state.subs = items;
        saveSubsLocal();
        if (state.subs.length > 0 && !state.subs.some((s) => s.id === state.activeSubId)) {
            state.activeSubId = state.subs[0].id;
        }
        syncSubButtons();
        renderSubscriptionsPage();
        if (state.subs.length > 0) {
            fetchAllSubSummaries();
        }
    }

    async function subscribeCity(city) {
        const payload = {
            name: String(city.name || '').trim() || `${Number(city.lat).toFixed(2)}, ${Number(city.lon).toFixed(2)}`,
            lat: Number(city.lat),
            lon: Number(city.lon),
            admin1: city.admin1 || '',
            country: city.country || '',
        };
        try {
            const res = await fetchJSON('/api/subscriptions', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload),
            });
            state.subs = res.items || state.subs;
            state.activeSubId = res.item?.id || makeSubId(payload.lat, payload.lon);
            state.subDayFilter = 'all';
            saveSubsLocal();
            syncSubButtons();
            showToast(res.existed ? `已定位订阅城市 ${payload.name}` : `已订阅 ${payload.name}`, { type: 'success' });
            renderSubscriptionsPage();
            await ensureSubWeather(state.activeSubId, false);
            ensureSubStorms(state.activeSubId, false);
            ensureSubGlow(state.activeSubId, false);
        } catch (err) {
            showToast(`订阅失败: ${err.message}`, { type: 'danger' });
        }
    }

    async function unsubscribeCity(subId) {
        const target = state.subs.find((s) => s.id === subId);
        try {
            const res = await fetchJSON(`/api/subscriptions?sub_id=${encodeURIComponent(subId)}`, {
                method: 'DELETE',
            });
            state.subs = res.items || state.subs.filter((s) => s.id !== subId);
            state.subWeatherMap.delete(subId);
            state.subStormsMap.delete(subId);
            state.subGlowMap.delete(subId);
            if (state.activeSubId === subId) {
                state.activeSubId = state.subs[0]?.id || null;
                state.subDayFilter = 'all';
            }
            saveSubsLocal();
            syncSubButtons();
            showToast(`已取消订阅 ${target?.name || ''}`, { type: 'info' });
            renderSubscriptionsPage();
            if (state.activeSubId) {
                await ensureSubWeather(state.activeSubId, false);
            }
        } catch (err) {
            showToast(`取消订阅失败: ${err.message}`, { type: 'danger' });
        }
    }

    async function ensureSubWeather(subId, forceRefresh = false) {
        const sub = state.subs.find((s) => s.id === subId);
        if (!sub) return null;
        if (!forceRefresh && state.subWeatherMap.has(subId)) {
            renderSubscriptionsPage();
            return state.subWeatherMap.get(subId);
        }
        try {
            const qs = new URLSearchParams({
                lat: String(sub.lat),
                lon: String(sub.lon),
                name: sub.name,
                refresh: forceRefresh ? 'true' : 'false',
            });
            const data = await fetchJSON(`/api/weather/point?${qs.toString()}`);
            state.subWeatherMap.set(subId, data);
            renderSubscriptionsPage();
            return data;
        } catch (err) {
            showToast(`拉取 ${sub.name} 数据失败: ${err.message}`, { type: 'danger' });
            return null;
        }
    }

    async function ensureSubGlow(subId, forceRefresh = false) {
        const sub = state.subs.find((s) => s.id === subId);
        if (!sub) return null;
        if (!forceRefresh && state.subGlowMap.has(subId)) {
            return state.subGlowMap.get(subId);
        }
        try {
            const qs = new URLSearchParams({
                lat: String(sub.lat),
                lon: String(sub.lon),
                name: sub.name,
                refresh: forceRefresh ? 'true' : 'false',
            });
            const data = await fetchJSON(`/api/glow?${qs.toString()}`);
            state.subGlowMap.set(subId, data);
            renderSubscriptionsPage();
            return data;
        } catch (_) {
            return null;
        }
    }

    async function fetchAllSubSummaries() {
        await Promise.all(state.subs.map((s) => ensureSubWeather(s.id, false)));
        state.subs.forEach((s) => ensureSubGlow(s.id, false));
        if (state.activeSubId) {
            ensureSubStorms(state.activeSubId, false);
        }
    }

    async function ensureSubStorms(subId, forceRefresh = false) {
        const sub = state.subs.find((s) => s.id === subId);
        if (!sub) return null;
        if (!forceRefresh && state.subStormsMap.has(subId)) {
            renderSubStormsCard();
            return state.subStormsMap.get(subId);
        }
        if (state.subStormsLoading.has(subId)) return null;
        state.subStormsLoading.add(subId);
        renderSubStormsCard();
        try {
            const qs = new URLSearchParams({
                city_name: sub.name,
                lat: String(sub.lat),
                lon: String(sub.lon),
                refresh: forceRefresh ? 'true' : 'false',
            });
            const data = await fetchJSON(`/api/storms?${qs.toString()}`);
            state.subStormsMap.set(subId, data.tracks || []);
            return data.tracks || [];
        } catch (err) {
            state.subStormsMap.set(subId, { error: err.message });
            return null;
        } finally {
            state.subStormsLoading.delete(subId);
            renderSubStormsCard();
        }
    }

    function renderSubStormsCard() {
        const card = document.getElementById('sub-storms-card');
        const titleEl = document.getElementById('sub-storms-title');
        const badgeEl = document.getElementById('sub-storms-badge');
        const bodyEl = document.getElementById('sub-storms-body');
        if (!card || !bodyEl) return;

        const sub = state.subs.find((s) => s.id === state.activeSubId);
        if (!sub) {
            card.style.display = 'none';
            return;
        }
        card.style.display = '';
        titleEl.textContent = `${sub.name} · 未来 15 天天气过程跟踪（3h 粒度）`;

        if (state.subStormsLoading.has(sub.id)) {
            badgeEl.className = 'tag accent';
            badgeEl.textContent = '双模式扫描中…';
            bodyEl.innerHTML = '<div class="val-sub" style="padding:8px 2px;">正在交叉比对 GFS + ECMWF 未来 16 天逐 3 小时预报与积雪深度…</div>';
            return;
        }

        const cached = state.subStormsMap.get(sub.id);
        if (!cached) {
            badgeEl.className = 'tag neutral';
            badgeEl.textContent = '未扫描';
            bodyEl.innerHTML = '<div class="val-sub" style="padding:8px 2px;">点击右上角「重新扫描」查看未来 15 天降雪/降雨/降温/大风过程。</div>';
            return;
        }
        if (cached.error) {
            badgeEl.className = 'tag danger';
            badgeEl.textContent = '扫描失败';
            bodyEl.innerHTML = `<div class="val-sub" style="color:var(--danger);padding:8px 2px;">${esc(cached.error)}</div>`;
            return;
        }

        const tracks = Array.isArray(cached) ? cached : [];
        if (!tracks.length) {
            badgeEl.className = 'tag success';
            badgeEl.textContent = '● 未来 15 天平稳';
            bodyEl.innerHTML = '<div class="val-sub" style="padding:4px 2px;">未来 15 天（GFS + ECMWF 双模式）暂无达到阈值的降雪、降雨、降温或大风过程。</div>';
            return;
        }

        const tr = tracks[0];
        const stages = Array.isArray(tr.stages) && tr.stages.length ? tr.stages : (tr.latest_event ? [tr.latest_event] : []);
        const overall = tr.overall || {};
        const focal = tr.focal_event || stages[0] || {};
        const segs = overall.timeline_segments || [];
        const markers = overall.stage_markers || [];
        const tlTop = (tr.timeline || [])[0];

        const kindMeta = {
            snow: { icon: '❄', color: 'var(--purple)', grad: 'linear-gradient(90deg,#56baff,#5856d6,#af52de)' },
            rain: { icon: '🌧', color: 'var(--accent)', grad: 'linear-gradient(90deg,#30b0c7,#007aff,#5856d6)' },
            cold: { icon: '🥶', color: 'var(--indigo)', grad: 'linear-gradient(90deg,#5856d6,#30b0c7)' },
            wind: { icon: '💨', color: 'var(--warning)', grad: 'linear-gradient(90deg,#ff9500,#ff3b30)' },
        };

        badgeEl.className = 'tag purple';
        badgeEl.textContent = `● 1 城 1 卡 · 未来 15 天共 ${stages.length} 阶段`;

        // 1. 顶部带明确日期标注的 15 天时间推进进度条 + 焦点阶段刻度条
        const segBarsHtml = segs.map((seg) => {
            const bg = seg.grad ? `background-image:${seg.grad};` : 'background:transparent;';
            return `<div style="width:${Number(seg.pct || 0)}%;height:100%;${bg}" title="${esc(seg.start_cn)}~${esc(seg.end_cn)} ${esc(seg.label)}"></div>`;
        }).join('');

        const tickItemsHtml = [
            `<span class="mono" style="color:var(--text-sec);">今日 ${esc(overall.today_cn || '')}</span>`,
            ...markers.map((mk) => `<span class="mono" style="font-weight:700;color:${esc(mk.color)};">${esc(mk.icon)}${esc(mk.date_cn)} ${esc(mk.short_label)}</span>`),
            `<span class="mono" style="color:var(--text-sec);">${esc(overall.window_end_cn || '')}</span>`,
        ].join('');

        const fMeta = kindMeta[focal.kind] || kindMeta.snow;
        const fPct = Math.max(6, Math.min(100, Number(focal.stage_progress_pct || 15)));
        const fStartLbl = `${focal.start_md_cn || ''} ${(focal.start_time || '').slice(11, 13)}时`;
        const fEndLbl = `${focal.end_md_cn || ''} ${(focal.end_time || '').slice(11, 13)}时`;
        const fPeakTxt = focal.kind === 'snow'
            ? `峰值 ${focal.peak_slot || '--'} · 预计积雪 ${Number(focal.max_depth_cm || 0).toFixed(1)} cm`
            : `峰值 ${focal.peak_slot || '--'} (${focal.peak_slot_val || '--'})`;
        const fGradeTxt = focal.grade_label ? ` · ${focal.grade_label}` : '';
        const fBarTitle = focal.is_ongoing
            ? `过程进行中 · 阶段 ${focal.stage_no || 1} ${focal.severity_label || ''}${fGradeTxt} (${fPct}%)`
            : `临近倒计时 · 阶段 ${focal.stage_no || 1} ${focal.severity_label || ''}${fGradeTxt} (临近度 ${fPct}%)`;
        const fTickLeft = focal.is_ongoing ? `起：${fStartLbl}` : `今日 ${overall.today_cn || ''}`;
        const fTickMid = focal.is_ongoing
            ? `已进行 ${focal.elapsed_hours || 0}h · ${fPeakTxt}`
            : `${focal.lead_text || ''} · ${fPeakTxt}`;
        const fTickRight = focal.is_ongoing ? `止：${fEndLbl}` : `起报：${fStartLbl}（至${fEndLbl}）`;

        const axisHtml = `
            <div class="storm-axis-box">
                <div class="storm-axis-head">
                    <strong style="font-size:13px;">未来 15 天天气演变进程（${esc(overall.window_start_cn || '')} → ${esc(overall.window_end_cn || '')}）</strong>
                    <span class="val-sub mono">${esc(overall.chain_summary || '')}</span>
                </div>
                <div class="storm-axis-bar">${segBarsHtml}</div>
                <div class="storm-axis-ticks">${tickItemsHtml}</div>

                <div class="storm-focal-bar-box">
                    <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;font-size:12px;">
                        <strong style="color:${fMeta.color};">${esc(fBarTitle)}</strong>
                        <span class="val-sub mono">${esc(focal.consensus || '')}</span>
                    </div>
                    <div class="storm-focal-track">
                        <div class="storm-focal-fill" style="width:${fPct}%;background-image:${fMeta.grad};"></div>
                    </div>
                    <div class="storm-focal-ticks mono">
                        <span>${esc(fTickLeft)}</span>
                        <span style="color:${fMeta.color};font-weight:700;">${esc(fTickMid)}</span>
                        <span>${esc(fTickRight)}</span>
                    </div>
                </div>
            </div>
        `;

        // 2. 按时间先后推进串联的各阶段卡片（含每 3 小时积雪深度明细）
        const stagesHtml = stages.map((ev, idx) => {
            const isSnow = ev.kind === 'snow';
            const km = kindMeta[ev.kind] || kindMeta.snow;
            const slots = ev.slots_3h || [];
            const maxDepth = Number(ev.max_depth_cm || 0);
            const maxBar = Math.max(1, maxDepth, ...slots.map((s) => Number(s.depth_cm || 0)));
            const ecTotalTxt = ev.ec_total != null ? ` / EC ${Number(ev.ec_total).toFixed(1)}` : '';
            const ecDepthTxt = ev.ec_max_depth_cm != null ? ` / EC ${Number(ev.ec_max_depth_cm).toFixed(1)}` : '';

            const rowsHtml = slots.map((s) => {
                const depthVal = Number(s.depth_cm || 0);
                const gDep = Number(s.gfs_depth_cm || 0);
                const eDep = s.ec_depth_cm != null ? `/${Number(s.ec_depth_cm).toFixed(1)}` : '';
                const pct = Math.max(depthVal > 0 ? 6 : 0, Math.min(100, (depthVal / maxBar) * 100));
                const snowVal = Number(s.snow_cm || 0);
                const precipVal = Number(s.precip_mm || 0);
                const amountCell = isSnow
                    ? (snowVal >= 0.05 ? `<span style="color:var(--purple);font-weight:700;">❄ +${snowVal.toFixed(1)} cm</span>` : '<span style="color:var(--text-ter);">0</span>')
                    : (precipVal >= 0.1 ? `<span style="color:var(--accent);font-weight:700;">${precipVal.toFixed(1)} mm</span>` : '<span style="color:var(--text-ter);">0</span>');

                return `
                    <tr>
                        <td class="mono tabular" style="font-weight:600;white-space:nowrap;">${esc(s.span_label)}</td>
                        <td>${esc(s.weather_text)}</td>
                        <td class="col-right mono tabular">${amountCell}</td>
                        <td class="col-right mono tabular" style="white-space:nowrap;">
                            ${isSnow ? `<span class="storm-3h-bar-track"><span class="storm-3h-bar-fill" style="width:${pct.toFixed(1)}%;"></span></span>` : ''}
                            <strong style="color:${depthVal >= 5 ? 'var(--purple)' : 'var(--text)'};">${depthVal.toFixed(1)} cm</strong>
                            <span class="sub-cell-sub"> (${gDep.toFixed(1)}${esc(eDep)})</span>
                        </td>
                        <td class="col-right mono tabular">${fmtTemp(s.temp_min, false)}~${fmtTemp(s.temp_max)}</td>
                        <td class="col-right mono tabular">${fmtWind(s.gust_max)}</td>
                    </tr>
                `;
            }).join('');

            return `
                <div class="storm-stage-node">
                    <span class="storm-stage-dot" style="background:${km.color};"></span>
                    <div class="storm-track-head">
                        <div class="storm-track-title">
                            <span class="tag ${esc(ev.tone || 'purple')} mono">阶段 ${ev.stage_no || idx + 1}</span>
                            <span>${esc(ev.date_span_cn || '')} · ${km.icon} ${esc(ev.severity_label || '')}</span>
                            ${ev.grade_label ? `<span class="tag ${esc(ev.tone || 'purple')}">${esc(ev.grade_label)}</span>` : ''}
                            <span class="tag ${esc(ev.consensus_tone || 'purple')}">${esc(ev.consensus || '双模式')}</span>
                        </div>
                        <span class="val-sub mono">${esc(ev.lead_text || '')} · 持续 ${ev.duration_hours || 0}h</span>
                    </div>

                    <div class="storm-kpi-row">
                        <div class="storm-kpi-pill">
                            <div class="storm-kpi-k">${isSnow ? '阶段累计降雪' : '阶段主指标'}</div>
                            <div class="storm-kpi-v mono" style="color:${km.color};">${Number(ev.primary_metric || 0).toFixed(1)} ${esc(ev.primary_unit || '')}</div>
                            <div class="storm-kpi-sub mono">GFS ${Number(ev.gfs_total || 0).toFixed(1)}${esc(ecTotalTxt)}</div>
                        </div>
                        ${isSnow ? `
                        <div class="storm-kpi-pill">
                            <div class="storm-kpi-k">预计最深积雪</div>
                            <div class="storm-kpi-v mono" style="color:${maxDepth >= 10 ? 'var(--danger)' : 'var(--purple)'};">${maxDepth.toFixed(1)} cm</div>
                            <div class="storm-kpi-sub mono">GFS ${Number(ev.gfs_max_depth_cm || 0).toFixed(1)}${esc(ecDepthTxt)} · ${esc(ev.depth_impact || '')}</div>
                        </div>` : ''}
                        <div class="storm-kpi-pill">
                            <div class="storm-kpi-k">最强 3 小时时段</div>
                            <div class="storm-kpi-v mono">${esc(ev.peak_slot_val || '--')}</div>
                            <div class="storm-kpi-sub mono">${esc(ev.peak_slot || '--')}</div>
                        </div>
                        <div class="storm-kpi-pill">
                            <div class="storm-kpi-k">最低气温 / 最大阵风</div>
                            <div class="storm-kpi-v mono">${fmtTemp(ev.min_temp)} / ${fmtWind(ev.max_gust)}</div>
                            <div class="storm-kpi-sub mono">${slots.length} 个 3h 时段</div>
                        </div>
                    </div>

                    <details class="storm-details" ${idx === 0 ? 'open' : ''}>
                        <summary>▾ 逐 3 小时${isSnow ? '降雪与预计积雪深度' : '天气演变'}明细（${slots.length} 个时段）</summary>
                        <div class="table-wrap" style="margin-top:8px;max-height:300px;overflow:auto;">
                            <table class="sub-wx-table">
                                <thead>
                                    <tr>
                                        <th>3 小时时段</th>
                                        <th>天气</th>
                                        <th class="col-right">${isSnow ? '3h 降雪' : '3h 降水'}</th>
                                        <th class="col-right">预计积雪深度 (GFS/EC)</th>
                                        <th class="col-right">气温区间</th>
                                        <th class="col-right">最大阵风</th>
                                    </tr>
                                </thead>
                                <tbody>${rowsHtml}</tbody>
                            </table>
                        </div>
                    </details>
                </div>
            `;
        }).join('');

        const tlHtml = tlTop
            ? `<div class="storm-timeline-strip" style="margin-top:10px;"><span class="tag neutral mono">${esc(tlTop.time)}</span><strong>${esc(tlTop.title)}</strong><span>${esc(tlTop.text)}</span></div>`
            : '';

        bodyEl.innerHTML = `${axisHtml}<div class="storm-stage-rail">${stagesHtml}</div>${tlHtml}`;
    }

    function syncSubButtons() {
        const id = makeSubId(state.location.lat, state.location.lon);
        const isSub = state.subs.some((s) => s.id === id);
        const cardBtn = document.getElementById('btn-card-sub');
        const fcBtn = document.getElementById('btn-forecast-sub');
        if (cardBtn) {
            cardBtn.textContent = isSub ? '★ 已订阅' : '☆ 订阅';
            cardBtn.classList.toggle('accent', isSub);
        }
        if (fcBtn) {
            fcBtn.textContent = isSub ? '★ 已订阅' : '☆ 订阅当前城市';
            fcBtn.classList.toggle('accent', isSub);
        }
    }

    function setupSubscriptionControls() {
        document.getElementById('btn-sub-quick-current')?.addEventListener('click', () => {
            subscribeCity(state.location);
        });

        document.querySelectorAll('[data-quick-sub]').forEach((btn) => {
            btn.addEventListener('click', () => {
                const [name, lat, lon, admin1, country] = btn.dataset.quickSub.split(',');
                subscribeCity({ name, lat: Number(lat), lon: Number(lon), admin1, country });
            });
        });

        document.querySelectorAll('#sub-step-seg .segment-btn').forEach((btn) => {
            btn.addEventListener('click', () => {
                switchSubView('.noop', 'none', btn);
                state.subStep = Number(btn.dataset.step) || 1;
                renderSubHourlyTable();
            });
        });

        document.querySelectorAll('#sub-cond-seg .segment-btn').forEach((btn) => {
            btn.addEventListener('click', () => {
                switchSubView('.noop', 'none', btn);
                state.subCondFilter = btn.dataset.cond || 'all';
                renderSubHourlyTable();
            });
        });

        document.getElementById('btn-sub-refresh')?.addEventListener('click', async () => {
            if (!state.activeSubId) return;
            await ensureSubWeather(state.activeSubId, true);
            await ensureSubStorms(state.activeSubId, true);
            showToast('订阅城市预报与15天跟踪已更新', { type: 'success' });
        });

        document.getElementById('btn-sub-storms-scan')?.addEventListener('click', async () => {
            if (!state.activeSubId) return;
            await ensureSubStorms(state.activeSubId, true);
            showToast('15 天双模式恶劣天气扫描完成', { type: 'success' });
        });

        document.getElementById('btn-sub-storms-push')?.addEventListener('click', async () => {
            const sub = state.subs.find((s) => s.id === state.activeSubId);
            if (!sub) return;
            showToast(`正在扫描并推送 ${sub.name} 15天跟踪实时卡至 Poster…`, { type: 'info', duration: 2200 });
            try {
                const res = await fetchJSON('/api/storms/push', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ kind: 'storm_tracker', city_name: sub.name, lat: sub.lat, lon: sub.lon }),
                });
                await ensureSubStorms(sub.id, false);
                loadPosterConfig();
                if (res.sent === 0) {
                    showToast(`${sub.name} 未来 15 天暂无达阈值恶劣天气过程`, { type: 'info', duration: 2800 });
                } else {
                    showToast(`已推送 ${sub.name} 跟踪实时卡（${res.succeeded}/${res.sent} 成功）`, {
                        type: res.ok ? 'success' : 'warning',
                    });
                }
            } catch (err) {
                showToast(err.message || '推送失败，请先在偏好设置配置 Poster', { type: 'danger', duration: 3500 });
            }
        });

        document.getElementById('btn-sub-locate-map')?.addEventListener('click', () => {
            const sub = state.subs.find((s) => s.id === state.activeSubId);
            if (!sub) return;
            switchPage('p-map', '气象地图');
            selectCity(sub.lat, sub.lon, sub.name);
        });

        document.getElementById('btn-sub-push-poster')?.addEventListener('click', async () => {
            const sub = state.subs.find((s) => s.id === state.activeSubId);
            if (!sub) return;
            showToast(`正在推送 ${sub.name} 多元素简报与实时卡至 Poster…`, { type: 'info', duration: 2200 });
            try {
                const res = await fetchJSON('/api/poster/push', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ kind: 'all', city_name: sub.name, lat: sub.lat, lon: sub.lon }),
                });
                showToast(`已推送 ${sub.name}（${res.succeeded}/${res.sent} 成功）`, {
                    type: res.ok ? 'success' : 'warning',
                });
                loadPosterConfig();
            } catch (err) {
                showToast(err.message || '推送失败，请先在偏好设置配置 Poster', { type: 'danger', duration: 3500 });
            }
        });

        document.getElementById('btn-sub-remove-active')?.addEventListener('click', async () => {
            const sub = state.subs.find((s) => s.id === state.activeSubId);
            if (!sub) return;
            const ok = await auiConfirm(`确定取消订阅「${sub.name}」吗？`, {
                title: '取消城市订阅',
                confirmText: '确认取消',
                danger: true,
            });
            if (ok) await unsubscribeCity(sub.id);
        });
    }

    function renderSubscriptionsPage() {
        const emptyCard = document.getElementById('sub-empty-card');
        const summaryGrid = document.getElementById('sub-summary-grid');
        const tableCard = document.getElementById('sub-table-card');
        const pillsEl = document.getElementById('sub-city-pills');
        if (!emptyCard || !pillsEl) return;

        if (!state.subs.length) {
            pillsEl.innerHTML = '';
            emptyCard.style.display = '';
            summaryGrid.style.display = 'none';
            tableCard.style.display = 'none';
            const stormsCard = document.getElementById('sub-storms-card');
            if (stormsCard) stormsCard.style.display = 'none';
            return;
        }

        emptyCard.style.display = 'none';
        summaryGrid.style.display = '';
        tableCard.style.display = '';

        // 1. 顶部已订阅城市胶囊条
        pillsEl.innerHTML = state.subs
            .map((s) => {
                const wx = state.subWeatherMap.get(s.id);
                const tStr = wx?.current?.temp != null ? ` ${fmtTempInt(wx.current.temp)}` : '';
                const active = s.id === state.activeSubId;
                return `
                    <div class="wx-sub-chip ${active ? 'active' : ''}" data-sub-pick="${esc(s.id)}">
                        <span>${esc(s.name)}<span class="mono">${esc(tStr)}</span></span>
                        <button type="button" class="wx-sub-chip-del" data-sub-del="${esc(s.id)}" title="取消订阅" aria-label="取消订阅">✕</button>
                    </div>
                `;
            })
            .join('');

        pillsEl.querySelectorAll('[data-sub-pick]').forEach((el) => {
            el.addEventListener('click', (e) => {
                if (e.target.closest('[data-sub-del]')) return;
                const id = el.dataset.subPick;
                state.activeSubId = id;
                state.subDayFilter = 'all';
                renderSubscriptionsPage();
                ensureSubWeather(id, false);
                ensureSubStorms(id, false);
            });
        });

        pillsEl.querySelectorAll('[data-sub-del]').forEach((btn) => {
            btn.addEventListener('click', (e) => {
                e.stopPropagation();
                unsubscribeCity(btn.dataset.subDel);
            });
        });

        // 2. 已订阅城市实时对比概览卡
        summaryGrid.innerHTML = state.subs
            .map((s) => {
                const wx = state.subWeatherMap.get(s.id);
                const cur = wx?.current;
                const today = wx?.daily?.[0];
                const active = s.id === state.activeSubId;
                const snowSub = cur && Number(cur.snow_depth_cm || 0) > 0.1
                    ? ` · ❄${Number(cur.snow_depth_cm).toFixed(0)}cm`
                    : '';
                const glowData = state.subGlowMap.get(s.id);
                const ssSc = Number(glowData?.today_sunset?.score || 0);
                const srSc = Number(glowData?.today_sunrise?.score || 0);
                let glowBadgeHtml = '';
                if (ssSc >= 70 || srSc >= 70) {
                    const useSs = ssSc >= srSc;
                    glowBadgeHtml = `<div class="glow-sub-badge">${useSs ? '🌇 晚霞' : '🌅 朝霞'} ${useSs ? ssSc : srSc}分</div>`;
                }
                return `
                    <div class="card interactive sub-summary-card ${active ? 'selected' : ''}" tabindex="0" data-sub-card="${esc(s.id)}">
                        <div class="val-sub" style="color:${active ? 'var(--accent)' : 'var(--text-sec)'};">● ${esc(s.name)} ${cur ? `· ${esc(cur.weather_text)}` : ''}</div>
                        <div class="val-big" style="color:${active ? 'var(--accent)' : 'var(--text)'};">${cur ? fmtTemp(cur.temp) : '--°'}</div>
                        <div class="val-sub">${today ? `${fmtTempInt(today.temp_min)} / ${fmtTempInt(today.temp_max)}` : '加载中…'} · ${cur ? fmtWind(cur.wind_speed) : '--'}${esc(snowSub)}</div>
                        ${glowBadgeHtml}
                    </div>
                `;
            })
            .join('');

        summaryGrid.querySelectorAll('[data-sub-card]').forEach((card) => {
            card.addEventListener('click', () => {
                const id = card.dataset.subCard;
                state.activeSubId = id;
                state.subDayFilter = 'all';
                renderSubscriptionsPage();
                ensureSubWeather(id, false);
                ensureSubStorms(id, false);
            });
        });

        // 3. 当前激活订阅城市的未来多天全时段列表
        const activeSub = state.subs.find((s) => s.id === state.activeSubId) || state.subs[0];
        state.activeSubId = activeSub.id;
        document.getElementById('sub-active-title').textContent = `${activeSub.name} · 未来 7 天全时段天气`;
        document.getElementById('sub-active-coord').textContent = `${activeSub.lat.toFixed(2)}°, ${activeSub.lon.toFixed(2)}°`;

        renderSubStormsCard();
        renderSubDayPills();
        renderSubHourlyTable();
    }

    function renderSubDayPills() {
        const container = document.getElementById('sub-day-pills');
        const wx = state.subWeatherMap.get(state.activeSubId);
        if (!container) return;
        const hourly = wx?.hourly || [];
        if (!hourly.length) {
            container.innerHTML = '';
            return;
        }

        const dayOrder = [];
        const daySet = new Set();
        hourly.forEach((h) => {
            const d = (h.time || '').slice(0, 10);
            if (d && !daySet.has(d)) {
                daySet.add(d);
                dayOrder.push(d);
            }
        });

        const dailyByDate = new Map((wx.daily || []).map((d) => [d.date, d]));
        const buttons = [
            `<button type="button" class="sub-day-btn ${state.subDayFilter === 'all' ? 'active' : ''}" data-day-val="all">
                <span class="day-top">全部 ${dayOrder.length} 天</span>
                <span class="day-sub">${hourly.length} 时段</span>
            </button>`,
            ...dayOrder.map((dateStr, idx) => {
                const dInfo = dailyByDate.get(dateStr);
                const subTxt = dInfo
                    ? `${fmtTempInt(dInfo.temp_min)}~${fmtTempInt(dInfo.temp_max)}${Number(dInfo.snowfall_sum || 0) >= 0.1 ? ' ❄' : ''}`
                    : dateStr.slice(5);
                return `
                    <button type="button" class="sub-day-btn ${state.subDayFilter === dateStr ? 'active' : ''}" data-day-val="${esc(dateStr)}">
                        <span class="day-top">${esc(fmtWeekday(dateStr, idx))}</span>
                        <span class="day-sub">${esc(subTxt)}</span>
                    </button>
                `;
            }),
        ];

        container.innerHTML = buttons.join('');
        container.querySelectorAll('[data-day-val]').forEach((btn) => {
            btn.addEventListener('click', () => {
                state.subDayFilter = btn.dataset.dayVal;
                renderSubDayPills();
                renderSubHourlyTable();
            });
        });
    }

    function renderSubHourlyTable() {
        const tbody = document.getElementById('sub-hourly-tbody');
        const countTag = document.getElementById('sub-row-count');
        const wx = state.subWeatherMap.get(state.activeSubId);
        if (!tbody) return;

        if (!wx) {
            countTag.textContent = '加载中…';
            tbody.innerHTML = '<tr><td colspan="9" class="table-empty">正在拉取未来 7 天全时段天气数据…</td></tr>';
            return;
        }

        const hourly = wx.hourly || [];
        const filtered = hourly.filter((item, idx) => {
            const dateStr = (item.time || '').slice(0, 10);
            if (state.subDayFilter !== 'all' && dateStr !== state.subDayFilter) return false;
            if (state.subStep === 3) {
                const hourNum = parseInt((item.time || '').slice(11, 13), 10);
                if (!Number.isNaN(hourNum) && hourNum % 3 !== 0) return false;
            }
            if (state.subCondFilter === 'precip') {
                return Number(item.precip || 0) > 0 || Number(item.precip_prob || 0) >= 30;
            }
            if (state.subCondFilter === 'snow') {
                return Number(item.snowfall || 0) > 0 || Number(item.snow_depth_cm || 0) >= 0.5;
            }
            if (state.subCondFilter === 'wind') {
                return Number(item.wind_speed || 0) >= 8.0;
            }
            return idx >= 0;
        });

        countTag.textContent = `${filtered.length} 条时段`;

        if (!filtered.length) {
            tbody.innerHTML = '<tr><td colspan="9" class="table-empty">当前筛选条件下无匹配时段</td></tr>';
            return;
        }

        let lastDate = '';
        const rowsHtml = [];
        const uniqueDates = Array.from(new Set(hourly.map((h) => (h.time || '').slice(0, 10))));

        filtered.forEach((h) => {
            const dateStr = (h.time || '').slice(0, 10);
            const hmStr = (h.time || '').slice(11, 16);
            const dayIdx = uniqueDates.indexOf(dateStr);

            if (state.subDayFilter === 'all' && dateStr !== lastDate) {
                lastDate = dateStr;
                rowsHtml.push(`
                    <tr class="day-divider-row">
                        <td colspan="9">${esc(fmtWeekday(dateStr, Math.max(0, dayIdx)))} · ${esc(dateStr)}</td>
                    </tr>
                `);
            }

            const precipMm = Number(h.precip || 0);
            const precipProb = h.precip_prob != null ? Math.round(h.precip_prob) : null;
            const precipCell = precipMm > 0 || (precipProb != null && precipProb >= 25)
                ? `<div class="sub-cell-main" style="color:var(--accent);">${precipMm.toFixed(1)} mm</div><div class="sub-cell-sub">概率 ${precipProb ?? '--'}%</div>`
                : `<div class="sub-cell-sub">0.0 mm · ${precipProb ?? 0}%</div>`;

            const snowCm = Number(h.snowfall || 0);
            const depthCm = Number(h.snow_depth_cm || 0);
            const snowCell = snowCm > 0 || depthCm >= 0.5
                ? `<div class="sub-cell-main" style="color:var(--purple);">❄ ${snowCm.toFixed(1)} cm</div><div class="sub-cell-sub">积雪 ${depthCm.toFixed(1)} cm</div>`
                : `<div class="sub-cell-sub">--</div>`;

            const visKm = h.visibility != null ? `${(h.visibility / 1000).toFixed(1)}km` : '--';
            const uvVal = h.uv != null ? Number(h.uv).toFixed(1) : '--';

            rowsHtml.push(`
                <tr>
                    <td>
                        <div class="cell-time-stack">
                            <span class="time-date">${esc(dateStr.slice(5))}</span>
                            <span class="time-clock">${esc(hmStr)}</span>
                        </div>
                    </td>
                    <td>
                        <div class="wx-cond-cell">${weatherSvg(h.weather_icon)}<span>${esc(h.weather_text)}</span></div>
                    </td>
                    <td class="col-right">
                        <div class="sub-cell-main">${fmtTemp(h.temp)}</div>
                        <div class="sub-cell-sub">体感 ${fmtTemp(h.apparent_temp)}</div>
                    </td>
                    <td class="col-right">${precipCell}</td>
                    <td class="col-right">${snowCell}</td>
                    <td class="col-right">
                        <div class="sub-cell-main">${fmtWind(h.wind_speed)}</div>
                        <div class="sub-cell-sub">${esc(fmtWindDir(h.wind_dir))} · 阵${fmtWind(h.wind_gusts)}</div>
                    </td>
                    <td class="col-right">
                        <div class="sub-cell-main">${h.humidity != null ? Math.round(h.humidity) + '%' : '--'}</div>
                        <div class="sub-cell-sub">露点 ${fmtTemp(h.dew_point)}</div>
                    </td>
                    <td class="col-right mono tabular">${h.pressure != null ? h.pressure.toFixed(1) + ' hPa' : '--'}</td>
                    <td class="col-right">
                        <div class="sub-cell-main">云 ${h.cloud != null ? Math.round(h.cloud) + '%' : '--'}</div>
                        <div class="sub-cell-sub">${esc(visKm)} · UV ${esc(uvVal)}</div>
                    </td>
                </tr>
            `);
        });

        tbody.innerHTML = rowsHtml.join('');
    }

    function setupPreferencesUI() {
        const tempSeg = document.getElementById('pref-temp-unit');
        tempSeg.querySelectorAll('.segment-btn').forEach((btn) => {
            btn.classList.toggle('active', btn.dataset.val === state.prefs.tempUnit);
            btn.addEventListener('click', () => {
                switchSubView('.noop', 'none', btn);
                state.prefs.tempUnit = btn.dataset.val;
                savePrefs();
                if (state.mapEngine) state.mapEngine.setUnits(state.prefs);
                renderLegend();
                renderPointCard();
                renderForecastPage();
                renderSubscriptionsPage();
            });
        });

        const windSeg = document.getElementById('pref-wind-unit');
        windSeg.querySelectorAll('.segment-btn').forEach((btn) => {
            btn.classList.toggle('active', btn.dataset.val === state.prefs.windUnit);
            btn.addEventListener('click', () => {
                switchSubView('.noop', 'none', btn);
                state.prefs.windUnit = btn.dataset.val;
                savePrefs();
                if (state.mapEngine) state.mapEngine.setUnits(state.prefs);
                renderLegend();
                renderPointCard();
                renderForecastPage();
                renderSubscriptionsPage();
            });
        });

        const opacityInput = document.getElementById('pref-opacity');
        const opacityVal = document.getElementById('pref-opacity-val');
        opacityInput.value = String(state.prefs.opacity);
        opacityVal.textContent = `${state.prefs.opacity}%`;
        opacityInput.addEventListener('input', () => {
            state.prefs.opacity = Number(opacityInput.value);
            opacityVal.textContent = `${state.prefs.opacity}%`;
            savePrefs();
            if (state.mapEngine) state.mapEngine.setOpacity(state.prefs.opacity / 100);
        });

        const partSeg = document.getElementById('pref-particles');
        partSeg.querySelectorAll('.segment-btn').forEach((btn) => {
            btn.classList.toggle('active', Number(btn.dataset.val) === state.prefs.particles);
            btn.addEventListener('click', () => {
                switchSubView('.noop', 'none', btn);
                state.prefs.particles = Number(btn.dataset.val);
                savePrefs();
                if (state.mapEngine) state.mapEngine.setParticleCount(state.prefs.particles);
            });
        });

        document.getElementById('btn-clear-cache').addEventListener('click', async () => {
            const ok = await auiConfirm('清空后下次单点查询将重新向 Open-Meteo 拉取，确定继续？', {
                title: '清空服务端缓存',
                confirmText: '确认清空',
                danger: true,
            });
            if (!ok) return;
            await fetchJSON('/api/cache/clear', { method: 'POST' });
            await loadGFSMeta(false);
            showToast('服务端缓存已清空', { type: 'success' });
        });

        setupPosterSettingsUI();
    }

    async function loadPosterConfig() {
        try {
            const cfg = await fetchJSON('/api/poster/config');
            renderPosterConfig(cfg);
        } catch (_) {}
    }

    function renderPosterConfig(cfg) {
        if (!cfg) return;
        const setVal = (id, v) => {
            const el = document.getElementById(id);
            if (el && v !== undefined && v !== null) el.value = String(v);
        };
        const setChk = (id, v) => {
            const el = document.getElementById(id);
            if (el) el.checked = !!v;
        };

        setChk('poster-enabled', cfg.enabled);
        setVal('poster-server-url', cfg.server_url || '');
        setVal('poster-channel', cfg.channel || 'weather');
        setVal('poster-gfs-url', cfg.gfs_public_url || '');
        setChk('poster-en-live', cfg.enable_live_card);
        setChk('poster-en-progress', cfg.enable_widget_progress);
        setChk('poster-en-brief', cfg.enable_daily_brief);
        setChk('poster-en-alerts', cfg.enable_alerts);
        setChk('poster-en-gfs', cfg.enable_gfs_bulletin);
        setChk('poster-en-storm', cfg.enable_storm_tracker ?? true);
        setChk('poster-en-glow', cfg.enable_glow ?? true);
        setChk('poster-subchannel-by-type', (cfg.subchannel_mode || 'by_type') !== 'none');
        setVal('poster-morning-time', cfg.morning_time || '07:30');
        setVal('poster-evening-time', cfg.evening_time || '20:00');
        setVal('poster-live-interval', cfg.live_card_interval_min || 30);
        setVal('poster-storm-hours', cfg.storm_interval_hours || 3);
        setVal('poster-glow-threshold', cfg.glow_threshold ?? 70);
        setVal('poster-th-snow', cfg.alert_snow_mm ?? 2.0);
        setVal('poster-th-rain', cfg.alert_rain_mm ?? 15);
        setVal('poster-th-drop', cfg.alert_temp_drop_c ?? 8);
        setVal('poster-th-wind', cfg.alert_wind_ms ?? 12);
        setVal('poster-th-aqi', cfg.alert_aqi ?? 150);
        setVal('poster-storm-snow', cfg.storm_snow_cm ?? 3.0);
        setVal('poster-storm-rain', cfg.storm_rain_mm ?? 35);
        setVal('poster-storm-cold', cfg.storm_cold_drop_c ?? 10);
        setVal('poster-storm-wind', cfg.storm_wind_ms ?? 14);

        const keyEl = document.getElementById('poster-push-key');
        if (keyEl) {
            keyEl.value = '';
            keyEl.placeholder = cfg.has_key ? `已保存 (${cfg.push_key_masked})，留空不修改` : '填入 Poster 推送密钥 pst_...';
        }

        const badge = document.getElementById('poster-key-status');
        if (badge) {
            if (cfg.enabled && cfg.has_key && cfg.server_url) {
                badge.className = 'tag success';
                badge.textContent = '● 自动推送已启用';
            } else if (cfg.has_key && cfg.server_url) {
                badge.className = 'tag accent';
                badge.textContent = '已配置（手动模式）';
            } else {
                badge.className = 'tag neutral';
                badge.textContent = '未配置';
            }
        }

        const logsWrap = document.getElementById('poster-logs-wrap');
        const logsList = document.getElementById('poster-logs-list');
        const logs = (cfg.logs || []).slice(0, 6);
        if (logsWrap && logsList) {
            if (!logs.length) {
                logsWrap.style.display = 'none';
            } else {
                logsWrap.style.display = '';
                logsList.innerHTML = logs
                    .map(
                        (item) => `
                        <div class="list-row" style="padding:8px 12px;">
                            <div class="list-row-main">
                                <span class="tag ${item.ok ? 'success' : 'danger'}">${esc(item.kind)}</span>
                                <span style="font-size:12px;font-weight:600;">${esc(item.target)}</span>
                                <span class="val-sub mono">${esc(item.detail)}</span>
                            </div>
                            <span class="val-sub mono">${esc(item.time)}</span>
                        </div>
                    `
                    )
                    .join('');
            }
        }
    }

    function collectPosterConfigPayload() {
        const g = (id) => document.getElementById(id);
        return {
            enabled: !!g('poster-enabled')?.checked,
            server_url: (g('poster-server-url')?.value || '').trim(),
            push_key: (g('poster-push-key')?.value || '').trim(),
            channel: (g('poster-channel')?.value || 'weather').trim(),
            subchannel_mode: g('poster-subchannel-by-type')?.checked === false ? 'none' : 'by_type',
            gfs_public_url: (g('poster-gfs-url')?.value || '').trim(),
            enable_live_card: !!g('poster-en-live')?.checked,
            enable_widget_progress: !!g('poster-en-progress')?.checked,
            enable_daily_brief: !!g('poster-en-brief')?.checked,
            enable_alerts: !!g('poster-en-alerts')?.checked,
            enable_gfs_bulletin: !!g('poster-en-gfs')?.checked,
            enable_storm_tracker: !!g('poster-en-storm')?.checked,
            enable_glow: !!g('poster-en-glow')?.checked,
            glow_threshold: Number(g('poster-glow-threshold')?.value || 70),
            morning_time: g('poster-morning-time')?.value || '07:30',
            evening_time: g('poster-evening-time')?.value || '20:00',
            live_card_interval_min: Number(g('poster-live-interval')?.value || 30),
            storm_interval_hours: Number(g('poster-storm-hours')?.value || 3),
            alert_snow_mm: Number(g('poster-th-snow')?.value || 2.0),
            alert_rain_mm: Number(g('poster-th-rain')?.value || 15),
            alert_temp_drop_c: Number(g('poster-th-drop')?.value || 8),
            alert_wind_ms: Number(g('poster-th-wind')?.value || 12),
            alert_aqi: Number(g('poster-th-aqi')?.value || 150),
            storm_snow_cm: Number(g('poster-storm-snow')?.value || 3.0),
            storm_rain_mm: Number(g('poster-storm-rain')?.value || 35),
            storm_cold_drop_c: Number(g('poster-storm-cold')?.value || 10),
            storm_wind_ms: Number(g('poster-storm-wind')?.value || 14),
        };
    }

    function setupPosterSettingsUI() {
        const saveBtn = document.getElementById('btn-poster-save');
        const testAllBtn = document.getElementById('btn-poster-test-all');

        const saveNow = async (silent = false) => {
            const payload = collectPosterConfigPayload();
            const cfg = await fetchJSON('/api/poster/config', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload),
            });
            renderPosterConfig(cfg);
            if (!silent) showToast('Poster 推送配置已保存', { type: 'success' });
            return cfg;
        };

        saveBtn?.addEventListener('click', async () => {
            try {
                await saveNow(false);
            } catch (err) {
                showToast(`保存失败: ${err.message}`, { type: 'danger' });
            }
        });

        const runManualPush = async (kind, label) => {
            try {
                await saveNow(true);
                showToast(`正在发送「${label}」至 Poster…`, { type: 'info', duration: 2200 });
                const res = await fetchJSON('/api/poster/push', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ kind }),
                });
                await loadPosterConfig();
                if (res.sent === 0 && res.detail) {
                    showToast(res.detail, { type: 'info', duration: 3000 });
                } else {
                    showToast(`推送完成：${res.succeeded}/${res.sent} 成功`, {
                        type: res.ok ? 'success' : 'warning',
                        duration: 3000,
                    });
                }
            } catch (err) {
                showToast(`推送失败: ${err.message}`, { type: 'danger', duration: 3500 });
            }
        };

        testAllBtn?.addEventListener('click', () => runManualPush('all', '全形态 5 种内容预览'));
        document.querySelectorAll('[data-poster-push]').forEach((btn) => {
            btn.addEventListener('click', () => runManualPush(btn.dataset.posterPush, btn.textContent.trim()));
        });
    }

    function startPlayback() {
        const frames = state.gfsMeta?.frames || [];
        if (frames.length < 2) {
            showToast('等待更多预报帧就绪后可播放', { type: 'info' });
            return;
        }
        state.playing = true;
        document.getElementById('icon-play').innerHTML =
            '<rect x="6" y="4" width="4" height="16"/><rect x="14" y="4" width="4" height="16"/>';
        state.playTimer = setInterval(() => {
            const count = (state.gfsMeta?.frames || []).length;
            if (count < 2) return stopPlayback();
            const next = (state.activeFrameIdx + 1) % count;
            selectFrame(next, false);
        }, 1200);
    }

    function stopPlayback() {
        state.playing = false;
        if (state.playTimer) {
            clearInterval(state.playTimer);
            state.playTimer = null;
        }
        const icon = document.getElementById('icon-play');
        if (icon) icon.innerHTML = '<polygon points="6 4 20 12 6 20 6 4"/>';
    }

    async function triggerSync(force) {
        try {
            await fetchJSON(`/api/gfs/sync?force=${force ? 'true' : 'false'}`, { method: 'POST' });
            showToast(force ? '已启动 GFS 纹理强制重建' : '已检查 NOAA GFS 最新周期', { type: 'info' });
            await loadGFSMeta(false);
        } catch (err) {
            showToast(`触发同步失败: ${err.message}`, { type: 'danger' });
        }
    }

    function selectCity(lat, lon, name) {
        state.userPickedLocation = true;
        saveLastLocation({ name, lat: Number(lat), lon: Number(lon) });
        if (state.mapEngine) state.mapEngine.flyTo(lat, lon, 7.2);
        loadPointWeather(lat, lon, name);
        renderPresetStrip();
    }

    function requestBrowserGps(timeoutMs = 7000) {
        return new Promise((resolve, reject) => {
            if (!navigator.geolocation) {
                reject(new Error('NO_GEO'));
                return;
            }
            if (!window.isSecureContext) {
                reject(new Error('INSECURE_CONTEXT'));
                return;
            }
            const onOk = (pos) => resolve({
                lat: pos.coords.latitude,
                lon: pos.coords.longitude,
                accuracy: pos.coords.accuracy,
            });
            // 优先使用快速 Wi-Fi / 基站 / GPS 混合定位（室内 0.5~2s 即可命中），避免高精度冷启动超时
            navigator.geolocation.getCurrentPosition(
                onOk,
                (firstErr) => {
                    if (firstErr && firstErr.code === 1) {
                        reject(firstErr);
                        return;
                    }
                    // 若混合定位异常，再兜底尝试高精度 GPS
                    navigator.geolocation.getCurrentPosition(
                        onOk,
                        (err) => reject(err),
                        { enableHighAccuracy: true, timeout: timeoutMs, maximumAge: 600000 }
                    );
                },
                { enableHighAccuracy: false, timeout: Math.min(5000, timeoutMs), maximumAge: 600000 }
            );
        });
    }

    async function locateUser({ silent = false, force = false } = {}) {
        const btn = document.getElementById('btn-locate-me');
        if (btn) btn.style.opacity = '0.6';

        const applyLocated = (lat, lon, name, zoom, notice, tone = 'success', persist = false) => {
            if (!force && state.userPickedLocation) return;
            if (persist) saveLastLocation({ name, lat: Number(lat), lon: Number(lon) });
            if (state.mapEngine) state.mapEngine.flyTo(lat, lon, zoom);
            loadPointWeather(lat, lon, name);
            renderPresetStrip();
            if (!silent && notice) {
                showToast(notice, { type: tone, duration: 3600 });
            }
        };

        try {
            // 1. 优先尝试浏览器原生定位（HTTPS / localhost 下可用，精度最高）
            const gps = await requestBrowserGps(7000);
            let cityName = '当前位置';
            try {
                const rev = await fetchJSON(`/api/reverse-geocode?lat=${gps.lat}&lon=${gps.lon}`);
                if (rev && rev.name) cityName = rev.name;
            } catch (_) {}
            applyLocated(gps.lat, gps.lon, cityName, 7.5, `已精准定位至 ${cityName}`, 'success', true);
            if (btn) btn.style.opacity = '';
            return;
        } catch (gpsErr) {
            // 2. 精确区分 HTTP 非安全上下文 / 拒绝权限 / 室内信号超时
            const isInsecure = gpsErr && gpsErr.message === 'INSECURE_CONTEXT';
            const isDenied = gpsErr && gpsErr.code === 1;
            const isTimeout = gpsErr && gpsErr.code === 3;
            try {
                const ipLoc = await fetchJSON('/api/locate/ip');
                if (ipLoc && ipLoc.lat != null && ipLoc.lon != null) {
                    const reason = isInsecure
                        ? 'HTTP 禁用定位'
                        : isDenied
                            ? '浏览器未授权定位权限'
                            : isTimeout
                                ? '室内定位信号超时'
                                : '浏览器定位暂不可用';
                    const msg = `${reason}，IP 粗略定位至 ${ipLoc.name}（可能偏至省会，建议直接搜索精确城市）`;
                    applyLocated(ipLoc.lat, ipLoc.lon, ipLoc.name, 6.2, msg, 'warning', false);
                    if (btn) btn.style.opacity = '';
                    return;
                }
            } catch (_) {}

            if (!silent) {
                const errMsg = isInsecure
                    ? '当前为 HTTP 访问，浏览器禁用定位，请改用 HTTPS 或手动搜索城市'
                    : isDenied
                        ? '浏览器未授权定位权限，请在地址栏允许或手动搜索城市'
                        : '室内 GPS 信号弱导致定位超时，请在搜索框输入城市名称';
                showToast(errMsg, { type: 'warning', duration: 3200 });
            }
        }
        if (btn) btn.style.opacity = '';
    }

    function registerSpotlightCommands() {
        if (!window.AUI || typeof window.AUI.registerCommands !== 'function') return;
        const cmds = [
            { title: '图层：累计降雪（Meteologix 分级等值线）', group: '气象图层', action: () => clickLayer('acc_snow') },
            { title: '图层：累计降水（Meteologix 分级等值线）', group: '气象图层', action: () => clickLayer('acc_precip') },
            { title: '图层：2m 气温分级图', group: '气象图层', action: () => clickLayer('temp') },
            { title: '图层：10m 风速分布', group: '气象图层', action: () => clickLayer('wind') },
            { title: '图层：积雪深度 (cm)', group: '气象图层', action: () => clickLayer('snow') },
            { title: '图层：海平面等压线', group: '气象图层', action: () => clickLayer('pressure') },
            { title: '触发 NOAA GFS 最新周期同步', group: 'GFS 引擎', action: () => triggerSync(false) },
            ...state.presets.slice(0, 8).map((c) => ({
                title: `定位 ${c.name} (${c.country})`,
                group: '快速定位',
                action: () => selectCity(Number(c.lat), Number(c.lon), c.name),
            })),
        ];
        window.AUI.registerCommands(cmds);
    }

    function clickLayer(layerKey) {
        switchPage('p-map', '气象地图');
        const btn = document.querySelector(`#layer-segmented .segment-btn[data-layer="${layerKey}"]`);
        if (btn) btn.click();
    }

    function syncMirroredThemeLabel() {
        const icon = document.getElementById('theme-icon')?.textContent || '🌓';
        const label = document.getElementById('theme-label')?.textContent || '自动';
        document.querySelectorAll('.theme-icon-mirror').forEach((el) => (el.textContent = icon));
        document.querySelectorAll('.theme-label-mirror').forEach((el) => (el.textContent = label));
    }

    // ==================== BOOTSTRAP ====================
    function init() {
        renderLegend();
        setupControls();

        state.mapEngine = new window.GFSMapEngine({
            containerId: 'weather-map',
            windCanvasId: 'wind-canvas',
            labelsCanvasId: 'labels-canvas',
            isDark: isDarkNow(),
            onPointClick: async (lat, lon) => {
                state.userPickedLocation = true;
                let pickedName = `${lat.toFixed(2)}°, ${lon.toFixed(2)}°`;
                loadPointWeather(lat, lon, pickedName);
                try {
                    const rev = await fetchJSON(`/api/reverse-geocode?lat=${lat}&lon=${lon}`);
                    if (rev && rev.name) {
                        pickedName = rev.name;
                        saveLastLocation({ name: pickedName, lat, lon });
                        loadPointWeather(lat, lon, pickedName);
                    }
                } catch (_) {}
            },
            onCursorSample: (lat, lon, sample) => {
                const pill = document.getElementById('wx-probe-pill');
                if (!sample) {
                    pill.classList.remove('visible');
                    return;
                }
                pill.classList.add('visible');
                document.getElementById('probe-coords').textContent =
                    `GFS · ${lat.toFixed(2)}°, ${lon.toFixed(2)}°`;
                document.getElementById('probe-temp').textContent = fmtTemp(sample.temp);
                document.getElementById('probe-wind').textContent = fmtWind(sample.wspd);
                document.getElementById('probe-press').textContent = `${sample.prmsl.toFixed(0)} hPa`;
                document.getElementById('probe-precip').textContent =
                    sample.accPrecip >= 0.1 ? `${sample.accPrecip.toFixed(1)} mm` : '0.0 mm';
                document.getElementById('probe-snowrate').textContent =
                    sample.accSnow >= 0.1 ? `${sample.accSnow.toFixed(1)} mm` : '0.0 mm';
                document.getElementById('probe-snod').textContent =
                    sample.snod >= 0.2 ? `${sample.snod.toFixed(1)} cm` : '0 cm';
            },
        });

        state.mapEngine.setUnits(state.prefs);
        state.mapEngine.setOpacity(state.prefs.opacity / 100);
        state.mapEngine.setParticleCount(state.prefs.particles);
        state.mapEngine.setMarker(state.location.lat, state.location.lon);

        if (window.AUI && typeof window.AUI.onThemeChange === 'function') {
            window.AUI.onThemeChange((dark) => {
                syncMirroredThemeLabel();
                if (state.mapEngine) state.mapEngine.setTheme(dark);
                renderMiniSparkline();
                renderHourlyChart();
            });
        }
        syncMirroredThemeLabel();

        window.addEventListener('aui:pagechange', (e) => {
            const pageId = e.detail?.pageId;
            const isMap = pageId === 'p-map';
            document.body.classList.toggle('mode-map', isMap);
            if (isMap) {
                requestAnimationFrame(() => state.mapEngine && state.mapEngine.resize());
            } else {
                stopPlayback();
                if (pageId === 'p-forecast') {
                    requestAnimationFrame(() => renderHourlyChart());
                } else if (pageId === 'p-subs') {
                    renderSubscriptionsPage();
                    if (state.activeSubId) {
                        ensureSubWeather(state.activeSubId, false);
                        ensureSubStorms(state.activeSubId, false);
                    }
                } else if (pageId === 'p-gfs') {
                    loadGFSMeta(false);
                } else if (pageId === 'p-settings') {
                    loadPosterConfig();
                }
            }
        });

        const initialActive = document.querySelector('.page.active')?.id || 'p-map';
        document.body.classList.toggle('mode-map', initialActive === 'p-map');

        window.addEventListener('resize', () => {
            renderMiniSparkline();
            if (!document.body.classList.contains('mode-map')) {
                renderHourlyChart();
            }
        });

        loadPresets();
        loadSubscriptions();
        loadPosterConfig();
        const savedLoc = loadSavedLocation();
        if (savedLoc) {
            state.location = savedLoc;
            state.userPickedLocation = true;
            state.mapEngine.flyTo(savedLoc.lat, savedLoc.lon, 7.0);
            loadPointWeather(savedLoc.lat, savedLoc.lon, savedLoc.name);
        } else {
            loadPointWeather(state.location.lat, state.location.lon, state.location.name);
            // 仅首次无历史城市时自动定位，避免不精准的 IP 定位覆盖用户已选定的鄂州等城市
            locateUser({ silent: true, force: false });
        }
        loadGFSMeta(true);
    }

    document.addEventListener('DOMContentLoaded', init);
})();
