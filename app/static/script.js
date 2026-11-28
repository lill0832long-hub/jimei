/**
 * AI 财务系统 V5.1 — 前端交互引擎（Phase 1-3 曜石金融终端版）
 *
 * 职责：
 * - sidebar active 状态 + 半透明高光玻璃滑动胶囊（移动中沿方向微拉伸，到位弹性回弹）
 * - Ctrl+K / ⌘K 全局快捷搜索聚焦
 * - KPI 卡片克制光标径向光斑 + 邻近边框局部提亮 + ≤2.2° 轻微 3D 倾斜
 * - 可选 /swarm-visual 深色工蜂布局体检 HUD（Ctrl+Shift+D 或顶栏按钮呼出）
 * - 手机端底部导航栏与抽屉式侧边栏
 */

(function() {
    var REDUCED_MOTION = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    var _lastCapsuleTop = null;
    var _stretchTimer = null;

    function _ensureCapsule(sidebar) {
        if (!sidebar) return null;
        var cap = sidebar.querySelector('#sidebarGlassCapsule');
        if (!cap) {
            cap = document.createElement('div');
            cap.id = 'sidebarGlassCapsule';
            cap.className = 'sidebar-active-capsule';
            cap.setAttribute('aria-hidden', 'true');
            sidebar.insertBefore(cap, sidebar.firstChild);
        }
        return cap;
    }

    function _syncSidebarCapsule(animate) {
        var sidebar = document.querySelector('.sidebar-nav');
        if (!sidebar) return;
        var activeEl = sidebar.querySelector('.sidebar-menu-item.sidebar-menu-active');
        var cap = _ensureCapsule(sidebar);
        if (!cap) return;

        if (!activeEl || activeEl.offsetParent === null) {
            cap.classList.remove('is-visible');
            sidebar.classList.remove('has-capsule');
            return;
        }

        // 计算目标相对 .sidebar-nav 内容顶部的精确位置（兼容内部滚动）
        var sbRect = sidebar.getBoundingClientRect();
        var elRect = activeEl.getBoundingClientRect();
        var targetTop = (elRect.top - sbRect.top) + sidebar.scrollTop;
        var targetH = elRect.height || 36;

        sidebar.classList.add('has-capsule');

        if (!animate || REDUCED_MOTION || _lastCapsuleTop === null || Math.abs(targetTop - _lastCapsuleTop) < 2) {
            var prevTrans = cap.style.transition;
            if (!animate) cap.style.transition = 'none';
            cap.style.height = targetH + 'px';
            cap.style.transform = 'translate3d(0,' + targetTop + 'px,0) scaleY(1)';
            cap.classList.add('is-visible');
            if (!animate) {
                cap.offsetHeight; // force reflow
                cap.style.transition = prevTrans || '';
            }
            _lastCapsuleTop = targetTop;
            return;
        }

        // Phase 2 弹性拉长：移动中沿垂直方向微拉伸，到位后弹性回弹
        var delta = targetTop - _lastCapsuleTop;
        var midTop = _lastCapsuleTop + delta * 0.55;
        var stretch = Math.min(1.22, 1 + Math.min(Math.abs(delta), 220) / 1000);

        if (_stretchTimer) clearTimeout(_stretchTimer);
        cap.style.height = targetH + 'px';
        cap.classList.add('is-visible', 'is-stretching');
        cap.style.transform = 'translate3d(0,' + midTop + 'px,0) scaleY(' + stretch.toFixed(3) + ')';

        _stretchTimer = setTimeout(function() {
            cap.classList.remove('is-stretching');
            cap.style.transform = 'translate3d(0,' + targetTop + 'px,0) scaleY(1)';
            _lastCapsuleTop = targetTop;
        }, 115);
    }

    // ── Sidebar 控制器 ──
    window.sidebarCtrl = {
        setActiveItem: function(pageKey) {
            if (!pageKey) return;
            document.querySelectorAll('.sidebar-menu-item').forEach(function(el) {
                el.classList.remove('sidebar-menu-active');
            });
            var activeEl = document.querySelector('.sidebar-menu-item[data-page="' + pageKey + '"]');
            if (activeEl) activeEl.classList.add('sidebar-menu-active');
            _syncSidebarCapsule(true);
        },
        syncCapsule: function(animate) {
            _syncSidebarCapsule(Boolean(animate));
        },
        openDrawer: function() {
            var overlay = document.querySelector('.drawer-overlay');
            var drawer = document.querySelector('.drawer-sidebar');
            if (overlay) overlay.classList.add('active');
            if (drawer) drawer.classList.add('open');
            document.body.style.overflow = 'hidden';
        },
        closeDrawer: function() {
            var overlay = document.querySelector('.drawer-overlay');
            var drawer = document.querySelector('.drawer-sidebar');
            if (overlay) overlay.classList.remove('active');
            if (drawer) drawer.classList.remove('open');
            document.body.style.overflow = '';
        },
        toggleDrawer: function() {
            var drawer = document.querySelector('.drawer-sidebar');
            if (drawer && drawer.classList.contains('open')) {
                window.sidebarCtrl.closeDrawer();
            } else {
                window.sidebarCtrl.openDrawer();
            }
        }
    };

    // ── 暗色主题 ──
    window.toggleDarkTheme = function() {
        var isDark = document.body.getAttribute('data-theme') !== 'dark';
        document.body.setAttribute('data-theme', isDark ? 'dark' : 'light');
        try { localStorage.setItem('theme', isDark ? 'dark' : 'light'); } catch(e) {}
    };

    // ── 手机端导航函数 ──
    window.navigateTo = function(page) {
        document.querySelectorAll('.bottom-nav-item').forEach(function(el) {
            el.classList.toggle('active', el.dataset.page === page);
        });
        window.sidebarCtrl.closeDrawer();
        window.location.href = '/?page=' + page;
    };

    // ── Phase 3：KPI 卡片克制光标光斑 + 边框提亮 + ≤2.2° 轻微 3D 倾斜（事件委托，零泄漏） ──
    var _activeTiltCard = null;
    var _tiltRaf = null;
    var _pendingEvt = null;

    function _applyKpiTilt() {
        _tiltRaf = null;
        if (!_pendingEvt || !_activeTiltCard) return;
        var card = _activeTiltCard;
        var rect = card.getBoundingClientRect();
        if (!rect.width || !rect.height) return;

        var x = _pendingEvt.clientX - rect.left;
        var y = _pendingEvt.clientY - rect.top;
        card.style.setProperty('--mx', x.toFixed(1) + 'px');
        card.style.setProperty('--my', y.toFixed(1) + 'px');

        if (!REDUCED_MOTION) {
            var nx = ((x / rect.width) - 0.5) * 2;   // -1..1
            var ny = ((y / rect.height) - 0.5) * 2;  // -1..1
            var maxTilt = 2.2;
            var rx = (-ny * maxTilt).toFixed(2);
            var ry = (nx * maxTilt).toFixed(2);
            card.classList.add('is-tilting');
            card.style.transform = 'perspective(820px) rotateX(' + rx + 'deg) rotateY(' + ry + 'deg) translateY(-2px)';
        }
    }

    function _resetKpiCard(card) {
        if (!card) return;
        card.classList.remove('is-tilting');
        card.style.transform = '';
    }

    document.addEventListener('pointermove', function(e) {
        var card = e.target && e.target.closest ? e.target.closest('.kpi-card, .kpi-hero-card') : null;
        if (_activeTiltCard && _activeTiltCard !== card) {
            _resetKpiCard(_activeTiltCard);
        }
        _activeTiltCard = card;
        if (!card) return;
        _pendingEvt = e;
        if (!_tiltRaf) {
            _tiltRaf = window.requestAnimationFrame(_applyKpiTilt);
        }
    }, { passive: true });

    document.addEventListener('pointerleave', function() {
        if (_activeTiltCard) {
            _resetKpiCard(_activeTiltCard);
            _activeTiltCard = null;
        }
    }, { passive: true });

    // ── Phase 2：Ctrl+K / ⌘K 聚焦快捷搜索 + Ctrl+Shift+D 切换 Swarm 布局体检 HUD ──
    document.addEventListener('keydown', function(e) {
        if ((e.ctrlKey || e.metaKey) && !e.shiftKey && e.key.toLowerCase() === 'k') {
            var inp = document.querySelector('.header-search-input input');
            if (inp) {
                e.preventDefault();
                inp.focus();
                inp.select();
            }
            return;
        }
        if ((e.ctrlKey || e.metaKey) && e.shiftKey && e.key.toLowerCase() === 'd') {
            e.preventDefault();
            if (window.swarmHud) window.swarmHud.toggle();
            return;
        }
        if (e.key === 'Escape') {
            var active = document.activeElement;
            if (active && active.closest && active.closest('.header-search-input')) {
                active.blur();
            } else if (window.swarmHud && window.swarmHud.isOpen()) {
                window.swarmHud.close();
            }
        }
    });

    // ── Phase 3：可选 /swarm-visual 深色工蜂布局体检 HUD（懒加载 swarm-core.js） ──
    window.swarmHud = (function() {
        var _open = false;
        var _bar = null;
        var _swarmLoaded = false;

        function _loadSwarmCore() {
            if (_swarmLoaded || window.SwarmCore) {
                _swarmLoaded = true;
                return;
            }
            var s = document.createElement('script');
            s.src = '/static/swarm-core.js';
            s.async = true;
            s.onload = function() { _swarmLoaded = true; _updateStats(); };
            document.head.appendChild(s);
        }

        function _scanOverflow() {
            document.querySelectorAll('.swarm-overflow-flag').forEach(function(el) {
                el.classList.remove('swarm-overflow-flag');
            });
            var count = 0;
            var docOverflow = document.documentElement.scrollWidth > window.innerWidth + 2;
            if (docOverflow) count++;
            document.querySelectorAll('.q-card, .tb-grid-card__content, .kpi-value').forEach(function(el) {
                if (el.scrollWidth > el.clientWidth + 4 && el.offsetParent !== null) {
                    el.classList.add('swarm-overflow-flag');
                    count++;
                }
            });
            return count;
        }

        function _updateStats() {
            if (!_bar) return;
            var ov = _scanOverflow();
            var activeItem = document.querySelector('.sidebar-menu-item.sidebar-menu-active');
            var pageName = activeItem ? (activeItem.getAttribute('data-page') || 'dashboard') : 'dashboard';
            var dot = _bar.querySelector('.swarm-hud-dot');
            var txt = _bar.querySelector('.swarm-hud-text');
            if (dot) dot.classList.toggle('is-warn', ov > 0);
            if (txt) {
                txt.textContent =
                    'SWARM HUD · ' + window.innerWidth + '×' + window.innerHeight +
                    ' · ' + pageName +
                    ' · 溢出:' + ov +
                    (window.SwarmCore ? ' · CORE:OK' : '');
            }
        }

        function open() {
            if (_open) return;
            _open = true;
            _loadSwarmCore();
            document.body.classList.add('swarm-hud-outline');
            var btn = document.getElementById('swarmHudToggleBtn');
            if (btn) btn.classList.add('is-active');

            _bar = document.createElement('div');
            _bar.id = 'swarmHudBar';
            _bar.className = 'swarm-hud-bar';
            _bar.innerHTML =
                '<span class="swarm-hud-dot"></span>' +
                '<span class="swarm-hud-text">SWARM HUD · 扫描中...</span>' +
                '<button class="swarm-hud-btn" type="button" data-act="rescan">重扫</button>' +
                '<button class="swarm-hud-btn" type="button" data-act="close">关闭</button>';
            _bar.addEventListener('click', function(ev) {
                var act = ev.target && ev.target.getAttribute ? ev.target.getAttribute('data-act') : '';
                if (act === 'rescan') _updateStats();
                if (act === 'close') close();
            });
            document.body.appendChild(_bar);
            _updateStats();
        }

        function close() {
            _open = false;
            document.body.classList.remove('swarm-hud-outline');
            document.querySelectorAll('.swarm-overflow-flag').forEach(function(el) {
                el.classList.remove('swarm-overflow-flag');
            });
            var btn = document.getElementById('swarmHudToggleBtn');
            if (btn) btn.classList.remove('is-active');
            if (_bar && _bar.parentNode) _bar.parentNode.removeChild(_bar);
            _bar = null;
        }

        return {
            open: open,
            close: close,
            toggle: function() { _open ? close() : open(); },
            isOpen: function() { return _open; },
            rescan: _updateStats
        };
    })();

    // ── DOMContentLoaded 初始化 ──
    document.addEventListener('DOMContentLoaded', function() {
        // 1. 初始化底部导航栏
        if (!document.getElementById('bottomNav')) {
            var nav = document.createElement('div');
            nav.id = 'bottomNav';
            nav.className = 'bottom-nav';
            nav.innerHTML =
                '<div class="bottom-nav-item active" data-page="dashboard" onclick="navigateTo(\'dashboard\')">' +
                    '<span class="q-icon">🏠</span><span>首页</span>' +
                '</div>' +
                '<div class="bottom-nav-item" data-page="journal" onclick="navigateTo(\'journal\')">' +
                    '<span class="q-icon">📝</span><span>凭证</span>' +
                '</div>' +
                '<div class="bottom-nav-item" data-page="reports_center" onclick="navigateTo(\'reports_center\')">' +
                    '<span class="q-icon">📊</span><span>报表</span>' +
                '</div>' +
                '<div class="bottom-nav-item" data-page="ai_assistant" onclick="navigateTo(\'ai_assistant\')">' +
                    '<span class="q-icon">🤖</span><span>AI</span>' +
                '</div>' +
                '<div class="bottom-nav-item" data-page="settings" onclick="navigateTo(\'settings\')">' +
                    '<span class="q-icon">⚙️</span><span>设置</span>' +
                '</div>';
            document.body.appendChild(nav);
        }

        // 2. 初始化抽屉
        if (!document.getElementById('drawerSidebar')) {
            var overlay = document.createElement('div');
            overlay.className = 'drawer-overlay';
            overlay.addEventListener('click', function() { window.sidebarCtrl.closeDrawer(); });
            document.body.appendChild(overlay);

            var drawer = document.createElement('div');
            drawer.id = 'drawerSidebar';
            drawer.className = 'drawer-sidebar';
            drawer.innerHTML =
                '<div style="padding:16px;display:flex;align-items:center;gap:10px;border-bottom:1px solid #D8DFE9">' +
                    '<img src="/static/icons/finance-logo.svg" style="width:24px;height:24px" alt="">' +
                    '<span style="font-size:17px;font-weight:700;color:#121721">AI财务系统</span>' +
                '</div>' +
                '<div id="drawerMenuContent" style="padding:8px"></div>';
            document.body.appendChild(drawer);
        }

        // 3. 同步 sidebar 菜单到抽屉
        var sidebar = document.querySelector('.sidebar-nav');
        var drawerMenu = document.getElementById('drawerMenuContent');
        if (sidebar && drawerMenu && drawerMenu.children.length === 0) {
            var items = sidebar.querySelectorAll('.sidebar-menu-item, .sidebar-group-header, .sidebar-bottom-item, .sidebar-collapse-row');
            items.forEach(function(item) {
                var clone = item.cloneNode(true);
                clone.style.display = '';
                clone.style.width = '100%';
                drawerMenu.appendChild(clone);
            });
        }

        // 3b. 抽屉菜单点击
        if (drawerMenu) {
            drawerMenu.addEventListener('click', function(e) {
                var btn = e.target.closest('.sidebar-menu-item');
                if (!btn) return;
                var page = btn.dataset.page;
                if (!page) return;
                window.sidebarCtrl.closeDrawer();
                window.location.href = '/?page=' + page;
            });
        }

        // 4. 侧边栏胶囊初始化（兼容 NiceGUI Vue 异步挂载 + DOM/Resize 同步）
        var _capRetries = 0;
        function initSidebarCapsule() {
            var sb = document.querySelector('.sidebar-nav');
            var activeEl = sb && sb.querySelector('.sidebar-menu-item.sidebar-menu-active');
            if (!sb || !activeEl) {
                if (_capRetries++ < 25) setTimeout(initSidebarCapsule, 120);
                return;
            }
            _syncSidebarCapsule(false);
            if (!sb.__capsuleObserver) {
                sb.__capsuleObserver = new MutationObserver(function(muts) {
                    // 忽略仅由胶囊自身引发的变更，避免递归
                    var onlySelf = muts.every(function(m) {
                        return m.target && m.target.id === 'sidebarGlassCapsule';
                    });
                    if (!onlySelf) _syncSidebarCapsule(false);
                });
                sb.__capsuleObserver.observe(sb, { childList: true, subtree: false });
            }
        }
        initSidebarCapsule();
        window.addEventListener('load', function() { _syncSidebarCapsule(false); });
        window.addEventListener('resize', function() {
            _syncSidebarCapsule(false);
            if (window.swarmHud && window.swarmHud.isOpen()) window.swarmHud.rescan();
        });

        // 5. 恢复主题
        try {
            if (localStorage.getItem('theme') === 'dark') {
                document.body.setAttribute('data-theme', 'dark');
            }
        } catch(e) {}
    });
})();
