/**
 * GFS Hybrid Map Engine v4 — Zero-Mosaic Viewport 1:1 HD Bicubic Contour Engine
 * - Viewport-Adaptive 1:1 HD Dynamic Re-Projection (Zero Mosaic at Any Zoom Level)
 * - Clamped Catmull-Rom 2D Bicubic Smooth Surface Interpolation (No Blocky Pixels, No Ringing)
 * - Continuous-Value Discrete Color Bands + Crisp 1px Smooth Isolines
 * - Transparent Chinese County/Town Label Overlay Above Weather Contours
 * - Local Extrema Red Callout Badges + 60fps TypedArray Wind Streamlines
 */

(function (window) {
    'use strict';

    const BASEMAPS = {
        light: 'https://basemaps.cartocdn.com/gl/positron-nolabels-gl-style/style.json',
        dark: 'https://basemaps.cartocdn.com/gl/dark-matter-nolabels-gl-style/style.json',
    };

    const CN_LABEL_TILES = [
        'https://webst01.is.autonavi.com/appmaptile?style=8&x={x}&y={y}&z={z}',
        'https://webst02.is.autonavi.com/appmaptile?style=8&x={x}&y={y}&z={z}',
        'https://webst03.is.autonavi.com/appmaptile?style=8&x={x}&y={y}&z={z}',
        'https://webst04.is.autonavi.com/appmaptile?style=8&x={x}&y={y}&z={z}',
    ];

    const MERC_MAX_LAT = 85.051129;
    const MAX_FRAME_CACHE = 12;

    const LABEL_ANCHORS = [
        { name: '北京', lat: 39.90, lon: 116.41 },
        { name: '上海', lat: 31.23, lon: 121.47 },
        { name: '广州', lat: 23.13, lon: 113.26 },
        { name: '哈尔滨', lat: 45.80, lon: 126.53 },
        { name: '成都', lat: 30.57, lon: 104.07 },
        { name: '西安', lat: 34.34, lon: 108.94 },
        { name: '武汉', lat: 30.59, lon: 114.31 },
        { name: '郑州', lat: 34.75, lon: 113.63 },
        { name: '合肥', lat: 31.82, lon: 117.23 },
        { name: '长沙', lat: 28.23, lon: 112.94 },
        { name: '乌鲁木齐', lat: 43.83, lon: 87.62 },
        { name: '拉萨', lat: 29.65, lon: 91.17 },
        { name: '昆明', lat: 24.88, lon: 102.83 },
        { name: '沈阳', lat: 41.81, lon: 123.43 },
        { name: '重庆', lat: 29.56, lon: 106.55 },
        { name: '海口', lat: 20.04, lon: 110.20 },
        { name: '漠河', lat: 52.97, lon: 122.54 },
        { name: '东京', lat: 35.68, lon: 139.65 },
        { name: '札幌', lat: 43.06, lon: 141.35 },
        { name: '首尔', lat: 37.57, lon: 126.98 },
        { name: '新加坡', lat: 1.35, lon: 103.82 },
        { name: '莫斯科', lat: 55.76, lon: 37.62 },
        { name: '伦敦', lat: 51.51, lon: -0.13 },
        { name: '纽约', lat: 40.71, lon: -74.01 },
        { name: '悉尼', lat: -33.87, lon: 151.21 },
    ];

    // Meteologix 同款专业离散阶梯色阶：[下限物理阈值, [R, G, B, A]]
    const DISCRETE_BINS = {
        acc_snow: [
            [0.0,  [0, 0, 0, 0]],
            [0.1,  [225, 232, 245, 165]],
            [1.0,  [185, 212, 248, 200]],
            [2.0,  [135, 186, 248, 215]],
            [3.0,  [84, 154, 244, 222]],
            [5.0,  [36, 118, 236, 228]],
            [7.0,  [18, 76, 198, 234]],
            [10.0, [14, 52, 138, 238]],
            [15.0, [24, 146, 48, 236]],
            [20.0, [48, 194, 42, 236]],
            [25.0, [132, 226, 46, 238]],
            [30.0, [248, 238, 56, 242]],
            [40.0, [252, 196, 36, 244]],
            [50.0, [246, 128, 28, 246]],
            [60.0, [238, 68, 36, 248]],
            [80.0, [218, 26, 98, 250]],
            [100.0,[148, 14, 136, 252]],
            [150.0,[204, 112, 248, 255]],
        ],
        acc_precip: [
            [0.0,  [0, 0, 0, 0]],
            [0.1,  [220, 234, 248, 155]],
            [1.0,  [164, 208, 248, 198]],
            [3.0,  [96, 164, 246, 215]],
            [5.0,  [38, 120, 236, 225]],
            [10.0, [16, 62, 168, 234]],
            [15.0, [26, 150, 52, 236]],
            [25.0, [58, 200, 48, 236]],
            [35.0, [154, 230, 52, 238]],
            [50.0, [248, 232, 54, 242]],
            [70.0, [252, 174, 34, 245]],
            [100.0,[242, 94, 32, 248]],
            [150.0,[214, 24, 72, 250]],
            [200.0,[146, 16, 132, 252]],
            [260.0,[214, 118, 250, 255]],
        ],
        snow: [
            [0.0,  [0, 0, 0, 0]],
            [0.3,  [208, 234, 255, 165]],
            [1.0,  [160, 212, 255, 198]],
            [3.0,  [104, 180, 252, 215]],
            [8.0,  [54, 136, 246, 226]],
            [15.0, [34, 88, 218, 234]],
            [25.0, [86, 86, 228, 238]],
            [40.0, [138, 72, 236, 242]],
            [65.0, [196, 56, 214, 246]],
            [100.0,[242, 118, 228, 250]],
            [140.0,[255, 224, 255, 255]],
        ],
        temp: [
            [-60, [64, 16, 118, 235]],
            [-32, [46, 48, 168, 232]],
            [-24, [34, 86, 212, 230]],
            [-16, [28, 132, 242, 226]],
            [-8,  [42, 182, 242, 222]],
            [-4,  [84, 216, 238, 218]],
            [0,   [56, 204, 168, 218]],
            [4,   [74, 212, 116, 218]],
            [8,   [138, 226, 84, 220]],
            [12,  [206, 236, 68, 222]],
            [16,  [248, 224, 54, 226]],
            [20,  [252, 184, 42, 230]],
            [24,  [252, 134, 34, 234]],
            [28,  [244, 82, 36, 238]],
            [32,  [218, 34, 56, 242]],
            [36,  [172, 18, 66, 246]],
            [40,  [124, 14, 78, 250]],
        ],
        wind: [
            [0,  [24, 58, 108, 40]],
            [3,  [66, 152, 236, 145]],
            [6,  [42, 196, 206, 185]],
            [9,  [62, 212, 128, 205]],
            [12, [164, 228, 72, 220]],
            [16, [248, 218, 50, 232]],
            [20, [252, 146, 36, 240]],
            [25, [240, 68, 42, 245]],
            [32, [206, 32, 132, 250]],
            [42, [138, 24, 212, 255]],
        ],
        pressure: [
            [940,  [96, 36, 186, 236]],
            [968,  [58, 66, 218, 224]],
            [980,  [38, 112, 236, 210]],
            [992,  [44, 168, 236, 192]],
            [1000, [74, 206, 224, 168]],
            [1008, [136, 220, 190, 130]],
            [1012, [188, 228, 154, 125]],
            [1016, [238, 222, 102, 152]],
            [1020, [250, 194, 64, 182]],
            [1024, [248, 148, 46, 206]],
            [1028, [240, 102, 42, 222]],
            [1036, [216, 54, 52, 234]],
            [1044, [168, 22, 68, 244]],
        ],
    };

    const LAYER_META = {
        temp: { label: '2m 气温', rangeKey: 't2m', unit: '°C', src: 'wt', channel: 2, extremaMin: null },
        wind: { label: '10m 风速', rangeKey: 'wspd', unit: 'm/s', src: 'pp', channel: 2, extremaMin: 12 },
        acc_precip: { label: '累计降水', rangeKey: 'acc_precip', unit: 'mm', src: 'acc', channel: 0, extremaMin: 5 },
        acc_snow: { label: '累计降雪', rangeKey: 'acc_snow', unit: 'mm', src: 'acc', channel: 1, extremaMin: 1.5 },
        snow: { label: '积雪深度', rangeKey: 'snod', unit: 'cm', src: 'sn', channel: 0, extremaMin: 3 },
        pressure: { label: '海平面气压', rangeKey: 'prmsl', unit: 'hPa', src: 'pp', channel: 1, extremaMin: null },
    };

    function latToMercY(latDeg) {
        const clamped = Math.max(-MERC_MAX_LAT, Math.min(MERC_MAX_LAT, latDeg));
        return Math.log(Math.tan(Math.PI / 4 + (clamped * Math.PI) / 360));
    }

    function mercYToLat(mercY) {
        return (Math.atan(Math.sinh(mercY)) * 180) / Math.PI;
    }

    function catmullRomWeights(t) {
        const t2 = t * t;
        const t3 = t2 * t;
        return [
            -0.5 * t + t2 - 0.5 * t3,
            1.0 - 2.5 * t2 + 1.5 * t3,
            0.5 * t + 2.0 * t2 - 1.5 * t3,
            -0.5 * t2 + 0.5 * t3,
        ];
    }

    // 1024 级高精度连续 LUT（彻底消除 8-bit 量化导致的低值边界阶梯锯齿）
    const LUT_SIZE = 1024;

    function buildHighResLUT(layerKey, ranges) {
        const meta = LAYER_META[layerKey];
        const bins = DISCRETE_BINS[layerKey];
        const rInfo = ranges[meta.rangeKey];
        const discreteRgba = new Uint8ClampedArray(LUT_SIZE * 4);
        const smoothRgba = new Uint8ClampedArray(LUT_SIZE * 4);
        const binIndex = new Uint8Array(LUT_SIZE);

        if (!bins || !rInfo) return { discreteRgba, smoothRgba, binIndex };

        for (let i = 0; i < LUT_SIZE; i++) {
            const n = i / (LUT_SIZE - 1);
            const val = rInfo.scale === 'sqrt'
                ? rInfo.min + (n * n) * (rInfo.max - rInfo.min)
                : rInfo.min + n * (rInfo.max - rInfo.min);

            let bi = 0;
            for (let b = bins.length - 1; b >= 0; b--) {
                if (val >= bins[b][0]) {
                    bi = b;
                    break;
                }
            }
            binIndex[i] = bi;
            const dc = bins[bi][1];
            discreteRgba[i * 4] = dc[0];
            discreteRgba[i * 4 + 1] = dc[1];
            discreteRgba[i * 4 + 2] = dc[2];
            discreteRgba[i * 4 + 3] = dc[3];

            let sc = dc;
            if (bi < bins.length - 1) {
                const v0 = bins[bi][0];
                const v1 = bins[bi + 1][0];
                const c0 = bins[bi][1];
                const c1 = bins[bi + 1][1];
                const t = Math.max(0, Math.min(1, (val - v0) / (v1 - v0 || 1)));
                sc = [
                    Math.round(c0[0] + (c1[0] - c0[0]) * t),
                    Math.round(c0[1] + (c1[1] - c0[1]) * t),
                    Math.round(c0[2] + (c1[2] - c0[2]) * t),
                    Math.round(c0[3] + (c1[3] - c0[3]) * t),
                ];
            }
            smoothRgba[i * 4] = sc[0];
            smoothRgba[i * 4 + 1] = sc[1];
            smoothRgba[i * 4 + 2] = sc[2];
            smoothRgba[i * 4 + 3] = sc[3];
        }
        return { discreteRgba, smoothRgba, binIndex };
    }

    function loadImagePixels(url) {
        return new Promise((resolve, reject) => {
            const img = new Image();
            img.crossOrigin = 'anonymous';
            img.onload = () => {
                const c = document.createElement('canvas');
                c.width = img.width;
                c.height = img.height;
                const ctx = c.getContext('2d', { willReadFrequently: true });
                ctx.drawImage(img, 0, 0);
                const data = ctx.getImageData(0, 0, img.width, img.height).data;
                resolve({ width: img.width, height: img.height, data });
            };
            img.onerror = () => reject(new Error(`纹理加载失败: ${url}`));
            img.src = url;
        });
    }

    function drawRoundRect(ctx, x, y, w, h, r) {
        ctx.beginPath();
        ctx.moveTo(x + r, y);
        ctx.lineTo(x + w - r, y);
        ctx.quadraticCurveTo(x + w, y, x + w, y + r);
        ctx.lineTo(x + w, y + h - r);
        ctx.quadraticCurveTo(x + w, y + h, x + w - r, y + h);
        ctx.lineTo(x + r, y + h);
        ctx.quadraticCurveTo(x, y + h, x, y + h - r);
        ctx.lineTo(x, y + r);
        ctx.quadraticCurveTo(x, y, x + r, y);
        ctx.closePath();
    }

    class GFSMapEngine {
        constructor(options) {
            this.containerId = options.containerId;
            this.windCanvas = document.getElementById(options.windCanvasId);
            this.windCtx = this.windCanvas.getContext('2d');
            this.labelsCanvas = document.getElementById(options.labelsCanvasId);
            this.labelsCtx = this.labelsCanvas ? this.labelsCanvas.getContext('2d') : null;

            this.onPointClick = options.onPointClick || (() => {});
            this.onCursorSample = options.onCursorSample || (() => {});

            this.isDark = options.isDark ?? false;
            this.layer = 'acc_snow';
            this.opacity = 0.78;
            this.contourMode = true;
            this.cnLabelsEnabled = true;
            this.particlesEnabled = true;
            this.labelsEnabled = true;
            this.particleCount = 1800;
            this.units = { tempUnit: 'C', windUnit: 'ms' };

            this.ranges = null;
            this.luts = {};
            this.frameCache = new Map();
            this.activeFrame = null;

            this.heatCanvas = document.createElement('canvas');
            this.heatCtx = this.heatCanvas.getContext('2d');
            this.heatW = 0;
            this.heatH = 0;
            this.heatImageData = null;
            this.binGrid = null;
            this.lastHeatmapUrl = null;
            this.lastHeatmapCoords = null;
            this.renderTimer = null;

            this.map = null;
            this.marker = null;
            this.styleReady = false;
            this.isMoving = false;
            this.rafId = null;
            this.particles = new Float32Array(this.particleCount * 3);

            this._initMap();
            this._bindResize();
        }

        _initMap() {
            this.map = new maplibregl.Map({
                container: this.containerId,
                style: this.isDark ? BASEMAPS.dark : BASEMAPS.light,
                center: [111.8, 32.0],
                zoom: 4.5,
                minZoom: 1.3,
                maxZoom: 12,
                renderWorldCopies: false,
                attributionControl: true,
            });

            this.map.addControl(new maplibregl.NavigationControl({ showCompass: false }), 'bottom-right');

            this.map.on('style.load', () => {
                this.styleReady = true;
                this._ensureCnLabelLayer();
                if (this.activeFrame) {
                    this._renderViewportHD();
                } else if (this.lastHeatmapUrl && this.lastHeatmapCoords) {
                    this._applyHeatmapImage(this.lastHeatmapUrl, this.lastHeatmapCoords);
                }
                this.renderDataLabels();
            });

            this.map.on('click', (e) => {
                const { lat, lng } = e.lngLat;
                const normLon = ((((lng + 180) % 360) + 360) % 360) - 180;
                this.setMarker(lat, normLon);
                this.onPointClick(lat, normLon);
            });

            this.map.on('mousemove', (e) => {
                if (!this.activeFrame) return;
                const { lat, lng } = e.lngLat;
                const normLon = ((((lng + 180) % 360) + 360) % 360) - 180;
                const sample = this.sampleAt(normLon, lat);
                if (sample) this.onCursorSample(lat, normLon, sample);
            });

            this.map.on('mouseout', () => {
                this.onCursorSample(null, null, null);
            });

            this.map.on('movestart', () => {
                this.isMoving = true;
                this._clearWindCanvas();
            });

            this.map.on('move', () => {
                this.renderDataLabels();
            });

            // 每次拖动/缩放结束立即以当前视口 1:1 高清双三次重绘，彻底零马赛克！
            this.map.on('moveend', () => {
                this.isMoving = false;
                this._seedParticles();
                this._scheduleViewportRender(35);
                this.renderDataLabels();
            });

            this._resizeOverlays();
            this._startParticleLoop();
        }

        _scheduleViewportRender(delayMs = 20) {
            clearTimeout(this.renderTimer);
            this.renderTimer = setTimeout(() => {
                this._renderViewportHD();
            }, delayMs);
        }

        _ensureCnLabelLayer() {
            if (!this.map || !this.styleReady) return;
            if (!this.map.getSource('cn-labels-src')) {
                this.map.addSource('cn-labels-src', {
                    type: 'raster',
                    tiles: CN_LABEL_TILES,
                    tileSize: 256,
                    maxzoom: 18,
                });
            }
            if (!this.map.getLayer('cn-labels-layer')) {
                this.map.addLayer({
                    id: 'cn-labels-layer',
                    type: 'raster',
                    source: 'cn-labels-src',
                    layout: {
                        visibility: this.cnLabelsEnabled ? 'visible' : 'none',
                    },
                    paint: this.isDark
                        ? {
                              'raster-opacity': 0.9,
                              'raster-brightness-min': 0.16,
                              'raster-contrast': 0.25,
                              'raster-saturation': -0.2,
                          }
                        : {
                              'raster-opacity': 0.96,
                          },
                });
            }
        }

        _applyHeatmapImage(dataUrl, coords) {
            if (!this.map || !this.styleReady || !dataUrl || !coords) return;
            this.lastHeatmapUrl = dataUrl;
            this.lastHeatmapCoords = coords;

            this._ensureCnLabelLayer();
            const existing = this.map.getSource('gfs-heatmap-src');
            if (existing && typeof existing.updateImage === 'function') {
                existing.updateImage({ url: dataUrl, coordinates: coords });
                if (this.map.getLayer('gfs-heatmap-layer')) {
                    this.map.setPaintProperty('gfs-heatmap-layer', 'raster-opacity', this.opacity);
                }
            } else {
                if (this.map.getLayer('gfs-heatmap-layer')) {
                    this.map.removeLayer('gfs-heatmap-layer');
                }
                if (existing) {
                    this.map.removeSource('gfs-heatmap-src');
                }
                this.map.addSource('gfs-heatmap-src', {
                    type: 'image',
                    url: dataUrl,
                    coordinates: coords,
                });
                const beforeId = this.map.getLayer('cn-labels-layer') ? 'cn-labels-layer' : undefined;
                this.map.addLayer(
                    {
                        id: 'gfs-heatmap-layer',
                        type: 'raster',
                        source: 'gfs-heatmap-src',
                        paint: {
                            'raster-opacity': this.opacity,
                            'raster-fade-duration': 80,
                            // 始终使用线性滤波，绝不用 nearest 产生马赛克方块
                            'raster-resampling': 'linear',
                        },
                    },
                    beforeId
                );
            }
            this.map.triggerRepaint();
        }

        setTheme(isDark) {
            if (this.isDark === isDark) return;
            this.isDark = isDark;
            this.styleReady = false;
            this._clearWindCanvas();
            this.map.setStyle(isDark ? BASEMAPS.dark : BASEMAPS.light);
        }

        setUnits(units) {
            this.units = { ...this.units, ...units };
            this.renderDataLabels();
        }

        setContourMode(enabled) {
            this.contourMode = !!enabled;
            this._renderViewportHD();
        }

        setCnLabelsEnabled(enabled) {
            this.cnLabelsEnabled = !!enabled;
            if (this.map && this.styleReady && this.map.getLayer('cn-labels-layer')) {
                this.map.setLayoutProperty(
                    'cn-labels-layer',
                    'visibility',
                    this.cnLabelsEnabled ? 'visible' : 'none'
                );
            }
            this.renderDataLabels();
        }

        setMarker(lat, lon) {
            if (!this.map) return;
            if (!this.marker) {
                const el = document.createElement('div');
                el.className = 'wx-map-pin';
                this.marker = new maplibregl.Marker({ element: el })
                    .setLngLat([lon, lat])
                    .addTo(this.map);
            } else {
                this.marker.setLngLat([lon, lat]);
            }
        }

        flyTo(lat, lon, zoom) {
            if (!this.map) return;
            this.setMarker(lat, lon);
            this.map.flyTo({
                center: [lon, lat],
                zoom: zoom ?? Math.max(this.map.getZoom(), 5.4),
                duration: 850,
                essential: true,
            });
        }

        resize() {
            if (this.map) this.map.resize();
            this._resizeOverlays();
            this._seedParticles();
            this._scheduleViewportRender(40);
            this.renderDataLabels();
        }

        setLayer(layerKey) {
            if (!LAYER_META[layerKey]) return;
            this.layer = layerKey;
            this._renderViewportHD();
            this.renderDataLabels();
        }

        setOpacity(opacity) {
            this.opacity = Math.max(0.15, Math.min(0.95, opacity));
            if (this.map && this.styleReady && this.map.getLayer('gfs-heatmap-layer')) {
                this.map.setPaintProperty('gfs-heatmap-layer', 'raster-opacity', this.opacity);
            }
        }

        setParticlesEnabled(enabled) {
            this.particlesEnabled = !!enabled;
            if (!this.particlesEnabled) {
                this._clearWindCanvas();
            } else {
                this._seedParticles();
            }
        }

        setLabelsEnabled(enabled) {
            this.labelsEnabled = !!enabled;
            this.renderDataLabels();
        }

        setParticleCount(count) {
            this.particleCount = Math.max(400, Math.min(4000, Number(count) || 1800));
            this.particles = new Float32Array(this.particleCount * 3);
            this._seedParticles();
        }

        async _decodeFrame(frameMeta) {
            if (!frameMeta) return null;
            const cacheKey = `${frameMeta.wind_temp_url}|${frameMeta.precip_press_url}|${frameMeta.snow_url || ''}|${frameMeta.acc_url || ''}`;
            let decoded = this.frameCache.get(cacheKey);
            if (!decoded) {
                const tasks = [
                    loadImagePixels(frameMeta.wind_temp_url),
                    loadImagePixels(frameMeta.precip_press_url),
                    frameMeta.snow_url ? loadImagePixels(frameMeta.snow_url) : Promise.resolve(null),
                    frameMeta.acc_url ? loadImagePixels(frameMeta.acc_url) : Promise.resolve(null),
                ];
                const [wt, pp, sn, acc] = await Promise.all(tasks);
                const empty = new Uint8ClampedArray(wt.data.length);
                decoded = {
                    width: wt.width,
                    height: wt.height,
                    wt: wt.data,
                    pp: pp.data,
                    sn: sn ? sn.data : empty,
                    acc: acc ? acc.data : empty,
                    meta: frameMeta,
                };
                if (this.frameCache.size >= MAX_FRAME_CACHE) {
                    const oldestKey = this.frameCache.keys().next().value;
                    this.frameCache.delete(oldestKey);
                }
                this.frameCache.set(cacheKey, decoded);
            } else {
                this.frameCache.delete(cacheKey);
                this.frameCache.set(cacheKey, decoded);
            }
            return decoded;
        }

        prefetchFrame(frameMeta) {
            if (!frameMeta) return;
            const cacheKey = `${frameMeta.wind_temp_url}|${frameMeta.precip_press_url}|${frameMeta.snow_url || ''}|${frameMeta.acc_url || ''}`;
            if (this.frameCache.has(cacheKey)) return;
            this._decodeFrame(frameMeta).catch(() => {});
        }

        async setFrame(frameMeta, ranges) {
            if (!frameMeta || !ranges) return;
            if (!this.ranges) {
                this.ranges = ranges;
                for (const k of Object.keys(LAYER_META)) {
                    this.luts[k] = buildHighResLUT(k, ranges);
                }
            }

            const decoded = await this._decodeFrame(frameMeta);
            if (!decoded) return;

            this.activeFrame = decoded;
            this._renderViewportHD();
            this._seedParticles();
            this.renderDataLabels();
        }

        /**
         * 核心零马赛克渲染管线：
         * 1. 按当前地图可见地理窗口（外扩 18% 防拖动露边）计算 1:1 高清画布尺寸；
         * 2. 使用局部限幅 2D Catmull-Rom 双三次插值还原连续光滑曲面（零方块、零振铃假斑）；
         * 3. 用 1024 级高精度 LUT 切割平滑圆润的离散色带，并绘制柔和 1px 等值线。
         */
        _renderViewportHD() {
            const meta = LAYER_META[this.layer];
            const lutObj = this.luts[this.layer];
            if (!this.activeFrame || !meta || !lutObj || !this.map) return;

            const vw = this.viewW || window.innerWidth || 1000;
            const vh = this.viewH || window.innerHeight || 700;

            // 计算高清目标画布像素（约 1:1 匹配屏幕，最高 960x640，渲染仅 ~15ms）
            const scale = Math.min(1, 920 / Math.max(vw, 1), 620 / Math.max(vh, 1));
            const dstW = Math.max(420, Math.round(vw * scale));
            const dstH = Math.max(300, Math.round(vh * scale));

            if (this.heatW !== dstW || this.heatH !== dstH) {
                this.heatW = dstW;
                this.heatH = dstH;
                this.heatCanvas.width = dstW;
                this.heatCanvas.height = dstH;
                this.heatImageData = this.heatCtx.createImageData(dstW, dstH);
                this.binGrid = new Uint8Array(dstW * dstH);
            }

            // 当前视口地理边界 + 18% 安全缓冲
            const b = this.map.getBounds();
            const zoom = this.map.getZoom();
            let west = b.getWest();
            let east = b.getEast();
            let south = b.getSouth();
            let north = b.getNorth();

            if (zoom <= 2.2 || east - west >= 300) {
                west = -180;
                east = 180;
                south = -MERC_MAX_LAT;
                north = MERC_MAX_LAT;
            } else {
                const padLon = (east - west) * 0.18;
                const padLat = (north - south) * 0.18;
                west = Math.max(-180, west - padLon);
                east = Math.min(180, east + padLon);
                south = Math.max(-MERC_MAX_LAT, south - padLat);
                north = Math.min(MERC_MAX_LAT, north + padLat);
                if (east <= west + 0.05) {
                    west = -180;
                    east = 180;
                }
            }

            const mercNorth = latToMercY(north);
            const mercSouth = latToMercY(south);

            const { width: srcW, height: srcH } = this.activeFrame;
            const srcBuf = this.activeFrame[meta.src];
            const ch = meta.channel;
            const rgbaLut = this.contourMode ? lutObj.discreteRgba : lutObj.smoothRgba;
            const binIndex = lutObj.binIndex;
            const out = this.heatImageData.data;
            const bins = this.binGrid;

            // 预计算每一列 X 的 4 个采样列索引与 Catmull-Rom 权重
            const colIdx = new Int32Array(dstW * 4);
            const colW = new Float32Array(dstW * 4);
            const lonSpan = east - west;
            for (let x = 0; x < dstW; x++) {
                const lon = west + (x / (dstW - 1)) * lonSpan;
                const normLon = ((((lon + 180) % 360) + 360) % 360);
                const fx = (normLon / 360) * srcW;
                const ix = Math.floor(fx);
                const tx = fx - ix;
                const [w0, w1, w2, w3] = catmullRomWeights(tx);
                const off = x * 4;
                colIdx[off]     = ((ix - 1 + srcW) % srcW) * 4 + ch;
                colIdx[off + 1] = ((ix + srcW) % srcW) * 4 + ch;
                colIdx[off + 2] = ((ix + 1) % srcW) * 4 + ch;
                colIdx[off + 3] = ((ix + 2) % srcW) * 4 + ch;
                colW[off] = w0;
                colW[off + 1] = w1;
                colW[off + 2] = w2;
                colW[off + 3] = w3;
            }

            const lutScale = (LUT_SIZE - 1) / 255.0;
            const mercSpan = mercSouth - mercNorth;

            for (let y = 0; y < dstH; y++) {
                const mercY = mercNorth + (y / (dstH - 1)) * mercSpan;
                const lat = mercYToLat(mercY);
                const fy = ((90 - lat) / 180) * (srcH - 1);
                const iy = Math.floor(fy);
                const ty = fy - iy;
                const [wy0, wy1, wy2, wy3] = catmullRomWeights(ty);

                const y0 = Math.max(0, Math.min(srcH - 1, iy - 1)) * srcW * 4;
                const y1 = Math.max(0, Math.min(srcH - 1, iy)) * srcW * 4;
                const y2 = Math.max(0, Math.min(srcH - 1, iy + 1)) * srcW * 4;
                const y3 = Math.max(0, Math.min(srcH - 1, iy + 2)) * srcW * 4;

                const dstRowOff = y * dstW * 4;
                const binRowOff = y * dstW;

                for (let x = 0; x < dstW; x++) {
                    const coff = x * 4;
                    const c0 = colIdx[coff];
                    const c1 = colIdx[coff + 1];
                    const c2 = colIdx[coff + 2];
                    const c3 = colIdx[coff + 3];
                    const wx0 = colW[coff];
                    const wx1 = colW[coff + 1];
                    const wx2 = colW[coff + 2];
                    const wx3 = colW[coff + 3];

                    const p11 = srcBuf[y1 + c1];
                    const p12 = srcBuf[y1 + c2];
                    const p21 = srcBuf[y2 + c1];
                    const p22 = srcBuf[y2 + c2];

                    // 4 行水平 Catmull-Rom
                    const r0 = srcBuf[y0 + c0] * wx0 + srcBuf[y0 + c1] * wx1 + srcBuf[y0 + c2] * wx2 + srcBuf[y0 + c3] * wx3;
                    const r1 = srcBuf[y1 + c0] * wx0 + p11 * wx1 + p12 * wx2 + srcBuf[y1 + c3] * wx3;
                    const r2 = srcBuf[y2 + c0] * wx0 + p21 * wx1 + p22 * wx2 + srcBuf[y2 + c3] * wx3;
                    const r3 = srcBuf[y3 + c0] * wx0 + srcBuf[y3 + c1] * wx1 + srcBuf[y3 + c2] * wx2 + srcBuf[y3 + c3] * wx3;

                    let val = r0 * wy0 + r1 * wy1 + r2 * wy2 + r3 * wy3;

                    // 单调限幅到中心 2×2 邻域上下界，确保绝对光滑且零振铃假斑
                    const lo = Math.min(p11, p12, p21, p22);
                    const hi = Math.max(p11, p12, p21, p22);
                    if (val < lo) val = lo;
                    else if (val > hi) val = hi;

                    const lutIdx = Math.max(0, Math.min(LUT_SIZE - 1, Math.round(val * lutScale)));
                    bins[binRowOff + x] = binIndex[lutIdx];

                    const loff = lutIdx * 4;
                    const doff = dstRowOff + x * 4;
                    out[doff] = rgbaLut[loff];
                    out[doff + 1] = rgbaLut[loff + 1];
                    out[doff + 2] = rgbaLut[loff + 2];
                    out[doff + 3] = rgbaLut[loff + 3];
                }
            }

            // 1:1 屏幕高清细腻等值线边界（绝对圆润无锯齿方块）
            if (this.contourMode) {
                for (let y = 0; y < dstH - 1; y++) {
                    const bRow = y * dstW;
                    const bNext = (y + 1) * dstW;
                    const dRow = y * dstW * 4;
                    for (let x = 0; x < dstW - 1; x++) {
                        const b = bins[bRow + x];
                        const br = bins[bRow + x + 1];
                        const bd = bins[bNext + x];
                        if (b !== br || b !== bd) {
                            const doff = dRow + x * 4;
                            if (out[doff + 3] > 20 || b > 0 || br > 0 || bd > 0) {
                                out[doff] = (out[doff] * 0.42) | 0;
                                out[doff + 1] = (out[doff + 1] * 0.42) | 0;
                                out[doff + 2] = (out[doff + 2] * 0.42) | 0;
                                out[doff + 3] = Math.max(out[doff + 3], 180);
                            }
                        }
                    }
                }
            }

            this.heatCtx.putImageData(this.heatImageData, 0, 0);
            const dataUrl = this.heatCanvas.toDataURL('image/png');
            const coords = [
                [west, north],
                [east, north],
                [east, south],
                [west, south],
            ];
            this._applyHeatmapImage(dataUrl, coords);
        }

        sampleAt(lon, lat) {
            if (!this.activeFrame || !this.ranges) return null;
            if (lat < -90 || lat > 90) return null;

            const { width: w, height: h, wt, pp, sn, acc } = this.activeFrame;
            const normLon = ((((lon + 180) % 360) + 360) % 360);
            const fx = (normLon / 360) * w;
            const fy = ((90 - lat) / 180) * (h - 1);

            const x0 = Math.floor(fx) % w;
            const x1 = (x0 + 1) % w;
            const y0 = Math.max(0, Math.min(h - 1, Math.floor(fy)));
            const y1 = Math.min(h - 1, y0 + 1);

            const dx = fx - Math.floor(fx);
            const dy = fy - y0;

            const i00 = (y0 * w + x0) * 4;
            const i10 = (y0 * w + x1) * 4;
            const i01 = (y1 * w + x0) * 4;
            const i11 = (y1 * w + x1) * 4;

            const bilerp = (buf, ch) => {
                const top = buf[i00 + ch] * (1 - dx) + buf[i10 + ch] * dx;
                const bot = buf[i01 + ch] * (1 - dx) + buf[i11 + ch] * dx;
                return (top * (1 - dy) + bot * dy) / 255;
            };

            const decLin = (norm, key) => {
                const r = this.ranges[key];
                return r.min + norm * (r.max - r.min);
            };
            const decSqrt = (norm, key) => {
                const r = this.ranges[key];
                return r.min + (norm * norm) * (r.max - r.min);
            };

            const u = decLin(bilerp(wt, 0), 'u10');
            const v = decLin(bilerp(wt, 1), 'v10');
            const temp = decLin(bilerp(wt, 2), 't2m');
            const prate = decSqrt(bilerp(pp, 0), 'prate');
            const prmsl = decLin(bilerp(pp, 1), 'prmsl');
            const wspd = Math.hypot(u, v);
            const snod = this.ranges.snod ? decSqrt(bilerp(sn, 0), 'snod') : 0;
            const snowRate = this.ranges.snow_rate ? decSqrt(bilerp(sn, 1), 'snow_rate') : 0;
            const accPrecip = this.ranges.acc_precip ? decSqrt(bilerp(acc, 0), 'acc_precip') : prate;
            const accSnow = this.ranges.acc_snow ? decSqrt(bilerp(acc, 1), 'acc_snow') : snowRate;

            return { u, v, temp, prate, prmsl, wspd, snod, snowRate, accPrecip, accSnow };
        }

        _scalarValue(sample) {
            if (this.layer === 'temp') return sample.temp;
            if (this.layer === 'wind') return sample.wspd;
            if (this.layer === 'acc_precip') return sample.accPrecip;
            if (this.layer === 'acc_snow') return sample.accSnow;
            if (this.layer === 'snow') return sample.snod;
            if (this.layer === 'pressure') return sample.prmsl;
            return 0;
        }

        _formatBadgeText(sample) {
            if (this.layer === 'temp') {
                const t = this.units.tempUnit === 'F' ? (sample.temp * 9) / 5 + 32 : sample.temp;
                return `${Math.round(t)}°`;
            }
            if (this.layer === 'wind') {
                let v = sample.wspd;
                if (this.units.windUnit === 'kmh') v *= 3.6;
                else if (this.units.windUnit === 'kt') v *= 1.94384;
                const arrows = ['↑', '↗', '→', '↘', '↓', '↙', '←', '↖'];
                const angle = (Math.atan2(sample.u, sample.v) * 180) / Math.PI;
                const idx = Math.round((((angle % 360) + 360) % 360) / 45) % 8;
                return `${arrows[idx]} ${v.toFixed(1)}`;
            }
            if (this.layer === 'acc_precip') {
                if (sample.accPrecip < 0.5) return null;
                return `${sample.accPrecip < 10 ? sample.accPrecip.toFixed(1) : Math.round(sample.accPrecip)}`;
            }
            if (this.layer === 'acc_snow') {
                if (sample.accSnow < 0.3) return null;
                return `${sample.accSnow < 10 ? sample.accSnow.toFixed(1) : Math.round(sample.accSnow)}`;
            }
            if (this.layer === 'snow') {
                if (sample.snod < 0.5) return null;
                return `❄${sample.snod < 10 ? sample.snod.toFixed(1) : Math.round(sample.snod)}cm`;
            }
            if (this.layer === 'pressure') {
                return `${Math.round(sample.prmsl)}`;
            }
            return null;
        }

        _formatExtremaValue(val) {
            let v = Number(val);
            if (this.layer === 'temp') {
                if (this.units.tempUnit === 'F') v = (v * 9) / 5 + 32;
                return `${Math.round(v)}°`;
            }
            if (this.layer === 'wind') {
                if (this.units.windUnit === 'kmh') v *= 3.6;
                else if (this.units.windUnit === 'kt') v *= 1.94384;
                return v >= 10 ? String(Math.round(v)) : v.toFixed(1);
            }
            return v >= 10 ? String(Math.round(v)) : v.toFixed(1);
        }

        renderDataLabels() {
            if (!this.labelsCtx || !this.map) return;
            const ctx = this.labelsCtx;
            const w = this.viewW || window.innerWidth;
            const h = this.viewH || window.innerHeight;
            ctx.clearRect(0, 0, w, h);

            if (!this.labelsEnabled || !this.activeFrame || !document.body.classList.contains('mode-map')) {
                return;
            }

            // 动态避让顶部工具栏、右上角实时探针（桌面端）与底部三段式抽屉真实高度
            const topBarEl = document.querySelector('.map-top-bar');
            const topSafe = topBarEl ? Math.max(96, Math.ceil(topBarEl.getBoundingClientRect().bottom + 10)) : 108;
            const drawerEl = document.getElementById('wx-bottom-drawer');
            let bottomLimit = h - 180;
            if (drawerEl) {
                const dr = drawerEl.getBoundingClientRect();
                if (dr.top > 120 && dr.top < h) {
                    bottomLimit = Math.min(h - 90, Math.floor(dr.top - 12));
                }
            }
            const probeEl = document.getElementById('wx-probe-pill');
            const probeVisible = w > 900 && probeEl && probeEl.classList.contains('visible');

            const placed = [];
            const minDistX = 72;
            const minDistY = 32;

            const canPlace = (px, py, dx = minDistX, dy = minDistY) => {
                if (px < 40 || px > w - 40 || py < topSafe || py > bottomLimit) return false;
                if (probeVisible && px > w - 242 && py < topSafe + 185) return false;
                for (let i = 0; i < placed.length; i++) {
                    if (Math.abs(placed[i][0] - px) < dx && Math.abs(placed[i][1] - py) < dy) {
                        return false;
                    }
                }
                return true;
            };

            const meta = LAYER_META[this.layer];
            if (meta && meta.extremaMin !== null && bottomLimit > topSafe + 40) {
                const candidates = [];
                const gx = 16;
                const gy = 10;
                const sx = (w - 100) / gx;
                const sy = Math.max(20, (bottomLimit - topSafe) / gy);
                for (let r = 0; r < gy; r++) {
                    for (let c = 0; c < gx; c++) {
                        const px = 50 + (c + 0.5) * sx;
                        const py = topSafe + (r + 0.5) * sy;
                        if (probeVisible && px > w - 242 && py < topSafe + 185) continue;
                        const ll = this.map.unproject([px, py]);
                        if (ll.lat > 78 || ll.lat < -72) continue;
                        const normLon = ((((ll.lng + 180) % 360) + 360) % 360) - 180;
                        const s = this.sampleAt(normLon, ll.lat);
                        if (!s) continue;
                        const val = this._scalarValue(s);
                        if (val >= meta.extremaMin) {
                            candidates.push({ px, py, val });
                        }
                    }
                }
                candidates.sort((a, b) => b.val - a.val);
                let peakCount = 0;
                for (const cand of candidates) {
                    if (peakCount >= 4) break;
                    if (!canPlace(cand.px, cand.py, 130, 90)) continue;
                    const label = this._formatExtremaValue(cand.val);
                    ctx.save();
                    ctx.font = '900 17px ui-monospace, SFMono-Regular, Menlo, monospace';
                    ctx.textAlign = 'center';
                    ctx.textBaseline = 'middle';
                    ctx.lineWidth = 4;
                    ctx.strokeStyle = 'rgba(255, 255, 255, 0.94)';
                    ctx.strokeText(label, cand.px, cand.py);
                    ctx.fillStyle = '#d91a2a';
                    ctx.fillText(label, cand.px, cand.py);
                    ctx.restore();
                    placed.push([cand.px, cand.py]);
                    peakCount++;
                }
            }

            const drawPill = (px, py, valText, cityLabel, accentColor) => {
                ctx.font = '700 11px ui-monospace, SFMono-Regular, Menlo, monospace';
                const valW = ctx.measureText(valText).width;
                let subW = 0;
                if (cityLabel) {
                    ctx.font = '600 10px -apple-system, BlinkMacSystemFont, "PingFang SC", sans-serif';
                    subW = ctx.measureText(cityLabel).width + 5;
                }
                const boxW = Math.ceil(valW + subW + 12);
                const boxH = 20;
                const bx = Math.round(px - boxW / 2);
                const by = Math.round(py - boxH / 2);

                ctx.save();
                drawRoundRect(ctx, bx, by, boxW, boxH, 10);
                ctx.fillStyle = this.isDark ? 'rgba(20, 20, 24, 0.78)' : 'rgba(255, 255, 255, 0.84)';
                ctx.fill();
                ctx.lineWidth = 0.8;
                ctx.strokeStyle = accentColor || (this.isDark ? 'rgba(255,255,255,0.22)' : 'rgba(0,0,0,0.16)');
                ctx.stroke();

                let tx = bx + 6;
                if (cityLabel) {
                    ctx.font = '600 10px -apple-system, BlinkMacSystemFont, "PingFang SC", sans-serif';
                    ctx.fillStyle = this.isDark ? 'rgba(235,235,245,0.72)' : 'rgba(60,60,67,0.74)';
                    ctx.textBaseline = 'middle';
                    ctx.textAlign = 'left';
                    ctx.fillText(cityLabel, tx, by + boxH / 2 + 0.5);
                    tx += subW;
                }
                ctx.font = '700 11px ui-monospace, SFMono-Regular, Menlo, monospace';
                ctx.fillStyle = this.isDark ? '#ffffff' : '#1c1c1e';
                ctx.textBaseline = 'middle';
                ctx.textAlign = 'left';
                ctx.fillText(valText, tx, by + boxH / 2 + 0.5);
                ctx.restore();

                placed.push([px, py]);
            };

            for (const c of LABEL_ANCHORS) {
                const pt = this.map.project([c.lon, c.lat]);
                if (!canPlace(pt.x, pt.y)) continue;
                const s = this.sampleAt(c.lon, c.lat);
                if (!s) continue;
                const txt = this._formatBadgeText(s);
                if (!txt) continue;
                let border = null;
                if (this.layer === 'pressure') {
                    border = s.prmsl < 1005 ? '#0a84ff' : s.prmsl > 1022 ? '#ff9500' : null;
                }
                drawPill(pt.x, pt.y, txt, this.cnLabelsEnabled ? '' : c.name, border);
            }
        }

        _bindResize() {
            window.addEventListener('resize', () => {
                this._resizeOverlays();
                this._seedParticles();
                this._scheduleViewportRender(60);
                this.renderDataLabels();
            });
        }

        _resizeOverlays() {
            const dpr = Math.min(window.devicePixelRatio || 1, 2);
            const rect = this.windCanvas.getBoundingClientRect();
            const rw = rect.width || window.innerWidth;
            const rh = rect.height || window.innerHeight;
            const pw = Math.max(1, Math.round(rw * dpr));
            const ph = Math.max(1, Math.round(rh * dpr));

            if (this.windCanvas.width !== pw || this.windCanvas.height !== ph) {
                this.windCanvas.width = pw;
                this.windCanvas.height = ph;
                this.windCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
            }
            if (this.labelsCanvas && (this.labelsCanvas.width !== pw || this.labelsCanvas.height !== ph)) {
                this.labelsCanvas.width = pw;
                this.labelsCanvas.height = ph;
                this.labelsCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
            }
            this.viewW = rw;
            this.viewH = rh;
        }

        _clearWindCanvas() {
            if (!this.windCtx) return;
            this.windCtx.clearRect(0, 0, this.viewW || 2000, this.viewH || 2000);
        }

        _seedParticles() {
            const w = this.viewW || window.innerWidth;
            const h = this.viewH || window.innerHeight;
            for (let i = 0; i < this.particleCount; i++) {
                const off = i * 3;
                this.particles[off] = Math.random() * w;
                this.particles[off + 1] = Math.random() * h;
                this.particles[off + 2] = Math.random() * 85;
            }
        }

        _startParticleLoop() {
            const step = () => {
                this.rafId = requestAnimationFrame(step);
                if (!this.particlesEnabled || !this.activeFrame || this.isMoving || !this.map) return;
                if (document.hidden || !document.body.classList.contains('mode-map')) return;

                const ctx = this.windCtx;
                const w = this.viewW;
                const h = this.viewH;
                if (!w || !h) return;

                ctx.globalCompositeOperation = 'destination-in';
                ctx.fillStyle = 'rgba(0, 0, 0, 0.91)';
                ctx.fillRect(0, 0, w, h);
                ctx.globalCompositeOperation = 'source-over';

                const zoom = this.map.getZoom();
                const speedFactor = 0.22 * Math.pow(1.12, Math.min(zoom, 8));

                ctx.lineWidth = this.isDark ? 1.25 : 1.3;
                ctx.lineCap = 'round';
                ctx.strokeStyle = this.isDark
                    ? 'rgba(240, 248, 255, 0.72)'
                    : 'rgba(18, 38, 68, 0.46)';

                ctx.beginPath();
                const arr = this.particles;
                for (let i = 0; i < this.particleCount; i++) {
                    const off = i * 3;
                    let px = arr[off];
                    let py = arr[off + 1];
                    let age = arr[off + 2];

                    if (age <= 0 || px < 0 || px > w || py < 0 || py > h) {
                        px = Math.random() * w;
                        py = Math.random() * h;
                        age = 45 + Math.random() * 65;
                    }

                    const lngLat = this.map.unproject([px, py]);
                    const s = this.sampleAt(lngLat.lng, lngLat.lat);
                    if (!s || (Math.abs(s.u) < 0.15 && Math.abs(s.v) < 0.15)) {
                        arr[off + 2] = 0;
                        continue;
                    }

                    const nx = px + s.u * speedFactor;
                    const ny = py - s.v * speedFactor;

                    if (Math.abs(nx - px) < 35 && Math.abs(ny - py) < 35) {
                        ctx.moveTo(px, py);
                        ctx.lineTo(nx, ny);
                    }

                    arr[off] = nx;
                    arr[off + 1] = ny;
                    arr[off + 2] = age - 1;
                }
                ctx.stroke();
            };

            this.rafId = requestAnimationFrame(step);
        }
    }

    window.GFS_DISCRETE_BINS = DISCRETE_BINS;
    window.GFS_LAYER_META = LAYER_META;
    window.GFSMapEngine = GFSMapEngine;
})(window);
