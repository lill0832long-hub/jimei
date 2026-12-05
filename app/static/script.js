/**
 * Nivo V2.1 — 前端交互引擎（瑞士私行 · 旗舰侧边栏 v3 版）
 *
 * 职责：
 * - Sidebar v3 六大交互体系：
 *   1. 滑动式选中指示器（弹性拉伸回弹 + 折叠/收起态自动追踪激活分组）
 *   2. 主菜单矢量图标 + 悬浮式瓷白二级导航面板（带悬停桥接与视口防裁切）
 *   3. 零重建 60fps 平滑折叠侧边栏 + 持久化
 *   4. CSS Grid 手风琴式子菜单（单组展开 + 导航自动展开）
 *   5. 右侧边缘拖拽调宽（180px–340px + 实时宽度标签 + 双击重置 224px）
 *   6. 一级分组 / 二级子项 / 底部工具项原生拖拽排序（保留 NiceGUI 事件 + 持久化 + 一键重置）
 * - Ctrl+K / ⌘K 全局快捷搜索聚焦
 * - KPI 卡片克制光标径向光斑 + 邻近边框局部提亮 + ≤2.2° 轻微 3D 倾斜
 * - 手机端底部导航栏与抽屉式侧边栏
 */

(function() {
    var REDUCED_MOTION = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    // 屏蔽 WebKit 横竖屏旋转与弹窗布局抖动时触发的无害 ResizeObserver loop 浏览器噪音
    if (!window.__nivoResizeObserverGuard) {
        window.__nivoResizeObserverGuard = true;
        window.addEventListener('error', function(e) {
            if (e && typeof e.message === 'string' && e.message.indexOf('ResizeObserver loop') !== -1) {
                if (typeof e.stopImmediatePropagation === 'function') e.stopImmediatePropagation();
                e.preventDefault();
            }
        });
    }

    // 非侧边栏直属页面与合并别名到主菜单 data-page 的映射表（保证高亮与分组展开 100% 同步）
    var _SIDEBAR_PAGE_ALIAS = {
        group: 'group_cockpit',
        voucher_detail: 'journal',
        journal_list: 'journal',
        journal_form: 'journal',
        voucher_template: 'journal',
        scheduled_vouchers: 'journal',
        tax: 'invoices',
        account_ledger: 'general_ledger',
        accounts: 'general_ledger',
        balance_sheet: 'reports_center',
        income_statement: 'reports_center',
        cash_flow: 'reports_center',
        cash_flow_statement: 'reports_center',
        trial_balance: 'reports_center',
        compare: 'charts',
        bank_reconciliation: 'cashier',
        'import': 'import_export',
        'export': 'import_export',
        audit_log: 'settings',
        about: 'settings',
        setup_wizard: 'settings',
        ar_ap: 'counterparties',
        aging: 'counterparties',
        statement: 'counterparties',
        portal_collab: 'counterparties'
    };

    // 将任意页面标识归一化为侧边栏与底部导航对应的主菜单标识
    function _resolveSidebarPage(pageKey) {
        if (!pageKey) return '';
        return _SIDEBAR_PAGE_ALIAS[pageKey] || pageKey;
    }

    // ── Sidebar v3 常量与持久化键 ──
    var LS_COLLAPSED  = 'nivo_sidebar_collapsed';
    var LS_WIDTH      = 'nivo_sidebar_width';
    var LS_OPEN_GROUP = 'nivo_sidebar_open_group';
    var LS_ORDER      = 'nivo_sidebar_order_v1';

    var DEFAULT_WIDTH        = 224;
    var TABLET_SIDEBAR_WIDTH = 192;
    var MIN_WIDTH            = 180;
    var MAX_WIDTH            = 340;
    var COLLAPSED_WIDTH      = 64;

    // ── 移动端 / 平板端响应式断点常量 ──
    var BP_MOBILE_MAX          = 767;
    var BP_TABLET_PORTRAIT_MAX = 900;
    var BP_TABLET_LANDSCAPE_MAX = 1199;

    var _lastCapsuleTop = null;
    var _stretchTimer = null;
    var _settleTimer = null;
    var _savedWidth = DEFAULT_WIDTH;
    var _isResizing = false;
    var _dragState = null;
    var _lastDragEndAt = 0;
    var _defaultOrder = null;
    var _lastViewportMode = null;
    var _lastViewportWidth = 0;
    var _lastDrawerOpenAt = 0;
    var _clientNavSeq = 0;
    var _inflightClientNavSeq = 0;
    var _inflightClientNavAt = 0;
    var _pendingNavSeqBeforeDrawer = 0;
    var _resizeTimer = null;
    var _orientSettleTimer = null;
    var _inputScrollTimer = null;

    // 兼容 WebKit 文本节点事件目标，安全向上查找匹配选择器的最近祖先元素
    function _closest(target, selector) {
        if (!target) return null;
        var el = target.nodeType === 1 ? target : target.parentElement;
        return el && typeof el.closest === 'function' ? el.closest(selector) : null;
    }

    // 判断当前焦点是否位于在树的可编辑表单控件内（避免 SPA 销毁节点后误判软键盘仍打开）
    function _isTextInputFocused() {
        var el = document.activeElement;
        if (!el || !el.tagName || (document.body && !document.body.contains(el))) return false;
        var tag = el.tagName.toUpperCase();
        return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || Boolean(el.isContentEditable);
    }

    // 判断当前页面是否存在已打开的 Quasar 模态弹窗，防止抽屉关闭或 ESC 穿透破坏弹窗锁
    function _hasOpenDialog() {
        var dlgs = document.querySelectorAll('.q-dialog .q-dialog__inner');
        for (var i = 0; i < dlgs.length; i++) {
            if (dlgs[i] && dlgs[i].offsetParent !== null) return true;
        }
        return false;
    }

    // 将主内容滚动区与窗口滚动条双阶段归零，彻底根治从长页切页后停留在空白底部的假白屏
    function _resetScrollTop() {
        // 执行单次主内容区与文档根滚动归零
        function doReset() {
            var mainArea = document.querySelector('.main-content-area');
            if (mainArea) mainArea.scrollTop = 0;
            if (document.documentElement) document.documentElement.scrollTop = 0;
            if (document.body) document.body.scrollTop = 0;
            try { window.scrollTo(0, 0); } catch (e) {}
        }
        doReset();
        if (window.requestAnimationFrame) {
            window.requestAnimationFrame(doReset);
        }
    }

    // 移动端表单/卡片金额输入框聚焦时平滑滚入可视居中区，防止软键盘遮挡
    function _scrollFocusedInputIntoView(targetEl) {
        if (!_isDrawerMode() || !targetEl || !targetEl.tagName) return;
        var tag = targetEl.tagName.toUpperCase();
        if (tag !== 'INPUT' && tag !== 'TEXTAREA' && tag !== 'SELECT') return;
        if (!_closest(targetEl, '.main-content-area, .q-dialog')) return;
        if (_inputScrollTimer) clearTimeout(_inputScrollTimer);
        _inputScrollTimer = setTimeout(function() {
            _inputScrollTimer = null;
            if (document.activeElement !== targetEl || typeof targetEl.getBoundingClientRect !== 'function') return;
            var rect = targetEl.getBoundingClientRect();
            var vvH = (window.visualViewport && window.visualViewport.height) || window.innerHeight || 0;
            if (vvH > 0 && (rect.bottom > vvH - 76 || rect.top < 64)) {
                try {
                    targetEl.scrollIntoView({ block: 'center', inline: 'nearest', behavior: 'auto' });
                } catch (e1) {
                    try { targetEl.scrollIntoView(false); } catch (e2) {}
                }
            }
        }, 260);
    }

    // 同步 iOS Safari visualViewport 软键盘弹出状态，防止底部导航栏悬浮遮挡输入框
    function _syncVisualViewport() {
        if (!document.body) return;
        var vv = window.visualViewport;
        if (!vv) {
            document.body.classList.remove('ios-keyboard-open');
            return;
        }
        var layoutH = window.innerHeight || (document.documentElement && document.documentElement.clientHeight) || 0;
        var kbOpen = _isDrawerMode() && _isTextInputFocused() && layoutH > 0 && vv.height < layoutH * 0.82;
        document.body.classList.toggle('ios-keyboard-open', kbOpen);
    }

    // 标记前端触发的新一轮 SPA 导航序号，用于防抽屉竞态误关
    function _markClientNavStart() {
        _clientNavSeq += 1;
        _inflightClientNavSeq = _clientNavSeq;
        _inflightClientNavAt = Date.now();
        _lastDrawerOpenAt = 0;
        _pendingNavSeqBeforeDrawer = 0;
    }
    var _chartResizeTimer = null;
    var _chartResizeSettleTimer = null;

    // 悬浮二级菜单 & 折叠态工具提示状态
    var _flyoutEl = null;
    var _flyoutHideTimer = null;
    var _tooltipEl = null;

    // 根据当前视口宽度判定响应式断点模式（mobile / tablet-portrait / tablet-landscape / desktop）
    function _getViewportMode() {
        var w = window.innerWidth || document.documentElement.clientWidth || 1280;
        if (w <= BP_MOBILE_MAX) return 'mobile';
        if (w <= BP_TABLET_PORTRAIT_MAX) return 'tablet-portrait';
        if (w <= BP_TABLET_LANDSCAPE_MAX) return 'tablet-landscape';
        return 'desktop';
    }

    // 判断当前视口是否处于侧边抽屉模式（≤900px 手机端与竖屏平板）
    function _isDrawerMode() {
        var w = window.innerWidth || document.documentElement.clientWidth || 1280;
        return w <= BP_TABLET_PORTRAIT_MAX;
    }

    // 检测当前设备是否为粗指针触控屏，用于跳过桌面悬停/拖拽/光斑监听
    function _isCoarsePointer() {
        if (!window.matchMedia) return false;
        return window.matchMedia('(hover: none)').matches || window.matchMedia('(pointer: coarse)').matches;
    }

    // 同步 body 上的 vp-* 响应式断点类名
    function _syncViewportClasses() {
        var mode = _getViewportMode();
        if (document.body && _lastViewportMode !== mode) {
            document.body.classList.remove('vp-mobile', 'vp-tablet-portrait', 'vp-tablet-landscape', 'vp-desktop');
            document.body.classList.add('vp-' + mode);
        }
        return mode;
    }

    // 获取移动端/竖屏平板侧边抽屉 DOM 元素
    function _getDrawer() {
        return document.getElementById('drawerSidebar') || document.querySelector('.drawer-sidebar') || _getSidebar();
    }

    // 获取移动端抽屉半透明遮罩层 DOM 元素
    function _getOverlay() {
        return document.getElementById('drawerOverlay') || document.querySelector('.drawer-overlay');
    }

    // 同步手机端底部快捷导航栏的选中高亮态与无障碍当前页标记
    function _syncBottomNavActive(pageKey) {
        if (!pageKey) return;
        var canonical = _resolveSidebarPage(pageKey);
        var items = document.querySelectorAll('#bottomNav .bottom-nav-item, .bottom-nav .bottom-nav-item');
        for (var i = 0; i < items.length; i++) {
            var item = items[i];
            var isMatch = item.getAttribute('data-page') === canonical;
            item.classList.toggle('active', isMatch);
            if (isMatch) {
                item.setAttribute('aria-current', 'page');
            } else {
                item.removeAttribute('aria-current');
            }
        }
    }

    var _chartResizeRaf = null;

    // 合并单帧触发页面内所有可见 ECharts 图表实例自适应重绘（按尺寸缓存跳过无变化图表）
    function _resizeAllCharts(force) {
        if (_chartResizeRaf && window.cancelAnimationFrame) {
            window.cancelAnimationFrame(_chartResizeRaf);
            _chartResizeRaf = null;
        }
        var run = function() {
            _chartResizeRaf = null;
            var nodes = document.querySelectorAll('[_echarts_instance_]');
            for (var i = 0; i < nodes.length; i++) {
                var el = nodes[i];
                if (!el || el.offsetParent === null) continue;
                var curW = el.clientWidth || 0;
                var curH = el.clientHeight || 0;
                if (!force && curW > 0 && curH > 0 && el.__nivoW === curW && el.__nivoH === curH) {
                    continue;
                }
                el.__nivoW = curW;
                el.__nivoH = curH;
                var resized = false;
                try {
                    if (typeof window.getElement === 'function' && el.id) {
                        var comp = window.getElement(el);
                        if (comp && comp.chart && typeof comp.chart.resize === 'function') {
                            comp.chart.resize();
                            resized = true;
                        }
                    }
                } catch (e1) {}
                if (!resized) {
                    try {
                        var vpc = el.__vueParentComponent;
                        if (vpc && vpc.proxy && vpc.proxy.chart && typeof vpc.proxy.chart.resize === 'function') {
                            vpc.proxy.chart.resize();
                            resized = true;
                        }
                    } catch (e2) {}
                }
                if (!resized && window.echarts && typeof window.echarts.getInstanceByDom === 'function') {
                    try {
                        var inst = window.echarts.getInstanceByDom(el);
                        if (inst && typeof inst.resize === 'function') {
                            inst.resize();
                        }
                    } catch (e3) {}
                }
            }
        };
        if (window.requestAnimationFrame) {
            _chartResizeRaf = window.requestAnimationFrame(run);
        } else {
            run();
        }
    }

    // 顶部页面标签栏横向溢出时将当前激活标签平滑滚入可视区域
    function _scrollActiveTabIntoView() {
        var run = function() {
            var row = document.querySelector('.tab-bar-row');
            var activeTab = row ? row.querySelector('.tab-item--active') : null;
            if (!row || !activeTab) return;
            if (row.scrollWidth <= row.clientWidth + 1) return;
            var rRect = row.getBoundingClientRect();
            var aRect = activeTab.getBoundingClientRect();
            if (aRect.left < rRect.left || aRect.right > rRect.right) {
                try {
                    if (activeTab.scrollIntoView) {
                        activeTab.scrollIntoView({ inline: 'nearest', block: 'nearest' });
                    }
                } catch (e) {}
            }
        };
        if (window.requestAnimationFrame) {
            window.requestAnimationFrame(run);
        } else {
            run();
        }
    }

    // 防抖调度全局图表重绘，屏幕旋转或断点切换时额外补发一次稳定态校准
    function _scheduleChartResize(delayMs, withSettle) {
        if (_chartResizeTimer) {
            clearTimeout(_chartResizeTimer);
            _chartResizeTimer = null;
        }
        _chartResizeTimer = setTimeout(function() {
            _chartResizeTimer = null;
            _resizeAllCharts(Boolean(withSettle));
        }, delayMs == null ? 120 : delayMs);
        if (withSettle) {
            if (_chartResizeSettleTimer) {
                clearTimeout(_chartResizeSettleTimer);
                _chartResizeSettleTimer = null;
            }
            _chartResizeSettleTimer = setTimeout(function() {
                _chartResizeSettleTimer = null;
                _resizeAllCharts(true);
            }, 400);
        }
    }

    // 安全读取 localStorage 键值（兼容隐私模式异常）
    function _lsGet(key) {
        try { return localStorage.getItem(key); } catch (e) { return null; }
    }
    // 安全写入 localStorage 键值
    function _lsSet(key, val) {
        try { localStorage.setItem(key, val); } catch (e) {}
    }
    // 安全删除 localStorage 键值
    function _lsRemove(key) {
        try { localStorage.removeItem(key); } catch (e) {}
    }

    // 获取左侧导航主容器元素
    function _getSidebar() {
        return document.querySelector('.sidebar-nav');
    }

    // 获取侧边栏中部可滚动主体容器
    function _getScrollBody(sidebar) {
        if (!sidebar) return null;
        return sidebar.querySelector('#sidebarScrollBody') || sidebar;
    }

    // ── 1. 滑动式选中指示器 ──
    // 确保侧边栏滑动瓷白胶囊节点存在并返回其引用
    function _ensureCapsule(scrollBody) {
        if (!scrollBody) return null;
        var cap = scrollBody.querySelector('#sidebarGlassCapsule');
        if (!cap) {
            cap = document.createElement('div');
            cap.id = 'sidebarGlassCapsule';
            cap.className = 'sidebar-active-capsule';
            cap.setAttribute('aria-hidden', 'true');
            scrollBody.insertBefore(cap, scrollBody.firstChild);
        }
        return cap;
    }

    // 更新侧边栏各一级分组的 has-active-child 激活标记
    function _updateActiveGroupMarkers(sidebar, activeEl) {
        if (!sidebar) return;
        var activeBlock = activeEl ? activeEl.closest('.sidebar-group-block') : null;
        sidebar.querySelectorAll('.sidebar-group-block').forEach(function(block) {
            block.classList.toggle('has-active-child', block === activeBlock);
        });
    }

    // 解析滑动胶囊应贴合的目标节点（折叠态或分组收起时回落至所属一级分组头）
    function _resolveCapsuleTarget(sidebar, scrollBody, activeEl) {
        if (!activeEl) return { el: null, isGroup: false };
        var isCollapsed = sidebar.classList.contains('sidebar-collapsed');
        var ownerBlock = activeEl.closest('.sidebar-group-block');
        if (ownerBlock && (isCollapsed || !ownerBlock.classList.contains('is-expanded'))) {
            var hdr = ownerBlock.querySelector('.sidebar-group-header');
            return { el: hdr, isGroup: true };
        }
        return { el: activeEl, isGroup: false };
    }

    // 同步滑动选中胶囊的高度与位置（含可选弹性拉伸过渡动画）
    function _syncSidebarCapsule(animate) {
        var sidebar = _getSidebar();
        if (!sidebar) return;
        var scrollBody = _getScrollBody(sidebar);
        if (!scrollBody) return;

        var activeEl = scrollBody.querySelector('.sidebar-menu-item.sidebar-menu-active');
        _updateActiveGroupMarkers(sidebar, activeEl);

        // 抽屉模式（≤900px）跳过滑动胶囊几何测算与强制回流，直接采用 CSS 轻量高亮态
        if (_isDrawerMode()) {
            sidebar.classList.remove('has-capsule');
            var existingCap = scrollBody.querySelector('#sidebarGlassCapsule');
            if (existingCap) existingCap.classList.remove('is-visible');
            return;
        }

        var cap = _ensureCapsule(scrollBody);
        if (!cap) return;

        var resolved = _resolveCapsuleTarget(sidebar, scrollBody, activeEl);
        var targetEl = resolved.el;
        if (!targetEl || targetEl.offsetParent === null) {
            cap.classList.remove('is-visible');
            sidebar.classList.remove('has-capsule');
            return;
        }

        var bodyRect = scrollBody.getBoundingClientRect();
        var elRect = targetEl.getBoundingClientRect();
        if (!elRect.height) return;

        var targetTop = (elRect.top - bodyRect.top) + scrollBody.scrollTop;
        var targetH = elRect.height;

        sidebar.classList.add('has-capsule');
        cap.classList.toggle('is-group-target', resolved.isGroup);

        if (!animate || REDUCED_MOTION || _lastCapsuleTop === null || Math.abs(targetTop - _lastCapsuleTop) < 2) {
            if (_stretchTimer) { clearTimeout(_stretchTimer); _stretchTimer = null; }
            var prevTrans = cap.style.transition;
            if (!animate) cap.style.transition = 'none';
            cap.classList.remove('is-stretching');
            cap.style.height = targetH + 'px';
            cap.style.transform = 'translate3d(0,' + targetTop.toFixed(1) + 'px,0) scaleY(1)';
            cap.classList.add('is-visible');
            if (!animate) {
                cap.offsetHeight; // force reflow
                cap.style.transition = prevTrans || '';
            }
            _lastCapsuleTop = targetTop;
            return;
        }

        // 移动中沿滑动方向弹性拉长，到位后 spring 回弹
        var delta = targetTop - _lastCapsuleTop;
        var midTop = _lastCapsuleTop + delta * 0.56;
        var stretch = Math.min(1.28, 1 + Math.min(Math.abs(delta), 280) / 900);

        if (_stretchTimer) clearTimeout(_stretchTimer);
        cap.style.height = targetH + 'px';
        cap.classList.add('is-visible', 'is-stretching');
        cap.style.transform = 'translate3d(0,' + midTop.toFixed(1) + 'px,0) scaleY(' + stretch.toFixed(3) + ')';

        _stretchTimer = setTimeout(function() {
            _stretchTimer = null;
            cap.classList.remove('is-stretching');
            cap.style.transform = 'translate3d(0,' + targetTop.toFixed(1) + 'px,0) scaleY(1)';
            _lastCapsuleTop = targetTop;
        }, 115);
    }

    // 延迟二次校准滑动胶囊位置（等待侧边栏折展过渡结束）
    function _scheduleCapsuleSettle(delayMs, animate) {
        if (_settleTimer) clearTimeout(_settleTimer);
        _settleTimer = setTimeout(function() {
            _settleTimer = null;
            _syncSidebarCapsule(Boolean(animate));
        }, delayMs || 300);
    }

    // ── 2. 悬浮式二级导航面板 & 折叠态工具提示 ──
    // 懒创建并返回悬浮二级导航面板容器，同时绑定鼠标桥接与点击路由代理
    function _ensureFlyout() {
        if (_flyoutEl && document.body.contains(_flyoutEl)) return _flyoutEl;
        _flyoutEl = document.createElement('div');
        _flyoutEl.id = 'sidebarFlyoutPopover';
        _flyoutEl.className = 'sidebar-flyout-popover';
        _flyoutEl.setAttribute('role', 'menu');
        _flyoutEl.addEventListener('mouseenter', function() {
            _cancelFlyoutHide();
        });
        _flyoutEl.addEventListener('mouseleave', function() {
            _scheduleFlyoutHide(170);
        });
        _flyoutEl.addEventListener('click', function(e) {
            var itemBtn = _closest(e.target, '.sidebar-flyout-item');
            if (!itemBtn) return;
            var pageKey = itemBtn.getAttribute('data-page');
            _hideFlyout(true);
            if (!pageKey) return;
            var realBtn = document.querySelector('.sidebar-nav .sidebar-menu-item[data-page="' + pageKey + '"]');
            if (realBtn) realBtn.click();
        });
        document.body.appendChild(_flyoutEl);
        return _flyoutEl;
    }

    // 懒创建并返回折叠态工具提示气泡节点
    function _ensureTooltip() {
        if (_tooltipEl && document.body.contains(_tooltipEl)) return _tooltipEl;
        _tooltipEl = document.createElement('div');
        _tooltipEl.id = 'sidebarUtilityTooltip';
        _tooltipEl.className = 'sidebar-utility-tooltip';
        _tooltipEl.setAttribute('role', 'tooltip');
        document.body.appendChild(_tooltipEl);
        return _tooltipEl;
    }

    // 在折叠态桌面侧边栏右侧展示指定锚点的中文名称气泡
    function _showTooltip(anchorEl, text) {
        if (!anchorEl || !text || _isDrawerMode() || _isCoarsePointer()) return;
        var sidebar = _getSidebar();
        if (!sidebar || !sidebar.classList.contains('sidebar-collapsed')) return;
        var tip = _ensureTooltip();
        var sbRect = sidebar.getBoundingClientRect();
        var rect = anchorEl.getBoundingClientRect();
        tip.textContent = text;
        tip.style.left = Math.round(sbRect.right + 10) + 'px';
        tip.style.top = Math.round(rect.top + rect.height / 2) + 'px';
        tip.classList.add('is-open');
    }

    // 隐藏折叠态工具提示气泡
    function _hideTooltip() {
        if (_tooltipEl) _tooltipEl.classList.remove('is-open');
    }

    // 取消延迟隐藏悬浮二级菜单的计时器
    function _cancelFlyoutHide() {
        if (_flyoutHideTimer) {
            clearTimeout(_flyoutHideTimer);
            _flyoutHideTimer = null;
        }
    }

    // 延迟关闭悬浮二级导航面板以支持鼠标跨缝移动
    function _scheduleFlyoutHide(delay) {
        _cancelFlyoutHide();
        _flyoutHideTimer = setTimeout(function() {
            _hideFlyout(true);
        }, delay == null ? 180 : delay);
    }

    // 立即关闭悬浮二级导航面板并清理分组高亮标记
    function _hideFlyout(immediate) {
        _cancelFlyoutHide();
        if (_flyoutEl) {
            _flyoutEl.classList.remove('is-open');
        }
        document.querySelectorAll('.sidebar-group-block.is-flyout-open').forEach(function(b) {
            b.classList.remove('is-flyout-open');
        });
        if (immediate) _hideTooltip();
    }

    // 为收起态或折叠态的一级分组头定位并展示悬浮二级导航面板
    function _openFlyoutForHeader(headerEl) {
        if (!headerEl || _dragState || _isResizing || _isDrawerMode() || _isCoarsePointer()) return;
        var sidebar = _getSidebar();
        var block = headerEl.closest('.sidebar-group-block');
        if (!sidebar || !block) return;

        var isCollapsed = sidebar.classList.contains('sidebar-collapsed');
        var isExpanded = block.classList.contains('is-expanded');
        // 仅在「侧边栏折叠态」或「展开态但当前分组处于折叠状态」时弹出悬浮二级导航
        if (!isCollapsed && isExpanded) {
            _hideFlyout(false);
            return;
        }

        _cancelFlyoutHide();
        _hideTooltip();

        var glabel = block.getAttribute('data-group-label') || '';
        var iconEl = headerEl.querySelector('.sidebar-group-icon');
        var itemButtons = block.querySelectorAll('.sidebar-group-body-inner .sidebar-menu-item');
        if (!itemButtons.length) return;

        var pop = _ensureFlyout();
        var html =
            '<div class="sidebar-flyout-header">' +
                '<span class="sidebar-flyout-header-icon">' + (iconEl ? iconEl.innerHTML : '') + '</span>' +
                '<span class="sidebar-flyout-title">' + glabel + '</span>' +
                '<span class="sidebar-flyout-count">' + itemButtons.length + '</span>' +
            '</div>' +
            '<div class="sidebar-flyout-list">';

        itemButtons.forEach(function(btn) {
            var page = btn.getAttribute('data-page') || '';
            var label = btn.getAttribute('data-label') || '';
            var isAct = btn.classList.contains('sidebar-menu-active');
            var subIcon = btn.querySelector('.sidebar-item-icon');
            html +=
                '<button type="button" class="sidebar-flyout-item' + (isAct ? ' is-active' : '') + '" data-page="' + page + '">' +
                    '<span class="sidebar-flyout-item-icon">' + (subIcon ? subIcon.innerHTML : '') + '</span>' +
                    '<span>' + label + '</span>' +
                '</button>';
        });
        html += '</div>';
        pop.innerHTML = html;

        // 标记高亮分组
        document.querySelectorAll('.sidebar-group-block.is-flyout-open').forEach(function(b) {
            if (b !== block) b.classList.remove('is-flyout-open');
        });
        block.classList.add('is-flyout-open');

        // 定位并防止超出视口底部
        var sbRect = sidebar.getBoundingClientRect();
        var hdrRect = headerEl.getBoundingClientRect();
        var popH = pop.offsetHeight || (48 + itemButtons.length * 36);
        var topPos = Math.max(66, Math.min(window.innerHeight - popH - 12, hdrRect.top - 6));

        pop.style.left = Math.round(sbRect.right + 10) + 'px';
        pop.style.top = Math.round(topPos) + 'px';
        pop.classList.add('is-open');
    }

    // ── 3. 平滑折叠侧边栏（按桌面 / 平板横屏 / 抽屉模式自适应宽度） ──
    // 应用侧边栏有效宽度（抽屉模式清除内联宽度由 CSS 接管）
    function _applyWidth(sidebar, px, animate) {
        if (!sidebar) return;
        if (_isDrawerMode()) {
            // 抽屉模式（≤900px）完全交由 responsive.css 控制固定抽屉宽，严禁内联宽度覆盖
            sidebar.style.width = '';
            sidebar.style.minWidth = '';
            return;
        }
        var mode = _getViewportMode();
        var isCol = sidebar.classList.contains('sidebar-collapsed');
        var effectivePx = isCol ? COLLAPSED_WIDTH : (mode === 'tablet-landscape' ? TABLET_SIDEBAR_WIDTH : px);
        var prevTrans = sidebar.style.transition;
        if (!animate) sidebar.style.transition = 'none';
        sidebar.style.width = effectivePx + 'px';
        sidebar.style.minWidth = effectivePx + 'px';
        if (!animate) {
            sidebar.offsetWidth; // force reflow
            sidebar.style.transition = prevTrans || '';
        }
    }

    // 切换侧边栏展开/收起状态并同步按钮文案、持久化键与图表宽度
    function _setCollapsed(collapsed, animate, persist) {
        var sidebar = _getSidebar();
        if (!sidebar) return;
        _hideFlyout(true);

        var isCol = _isDrawerMode() ? false : Boolean(collapsed);
        sidebar.classList.toggle('sidebar-collapsed', isCol);
        _applyWidth(sidebar, isCol ? COLLAPSED_WIDTH : _savedWidth, animate);

        var btn = sidebar.querySelector('#sidebarCollapseBtn');
        if (btn) {
            btn.setAttribute('aria-label', isCol ? '展开侧边栏' : '收起侧边栏');
            btn.setAttribute('title', isCol ? '展开侧边栏' : '收起侧边栏');
            var lbl = btn.querySelector('.sidebar-collapse-label');
            if (lbl) lbl.textContent = isCol ? '展开菜单' : '收起菜单';
        }

        if (persist !== false && !_isDrawerMode()) {
            _lsSet(LS_COLLAPSED, isCol ? '1' : '0');
        }
        _syncSidebarCapsule(Boolean(animate));
        if (animate) _scheduleCapsuleSettle(335, false);
        _scheduleChartResize(340, false);
    }

    // ── 4. 手风琴式子菜单 ──
    // 设置手风琴唯一展开的一级分组并同步持久化状态
    function _setOpenGroup(gkey, animate, persist) {
        var sidebar = _getSidebar();
        if (!sidebar) return;
        var blocks = sidebar.querySelectorAll('.sidebar-group-block');
        blocks.forEach(function(block) {
            var key = block.getAttribute('data-group');
            var shouldOpen = Boolean(gkey) && key === gkey;
            block.classList.toggle('is-expanded', shouldOpen);
            var hdr = block.querySelector('.sidebar-group-header');
            if (hdr) {
                hdr.classList.toggle('sidebar-group-header--expanded', shouldOpen);
                hdr.setAttribute('aria-expanded', shouldOpen ? 'true' : 'false');
            }
        });
        if (persist !== false) {
            _lsSet(LS_OPEN_GROUP, gkey || '__none__');
        }
        _syncSidebarCapsule(Boolean(animate));
        if (animate) _scheduleCapsuleSettle(300, false);
    }

    // 切换指定一级分组的展开/收起状态
    function _toggleGroup(gkey) {
        var sidebar = _getSidebar();
        if (!sidebar || !gkey) return;
        var block = sidebar.querySelector('.sidebar-group-block[data-group="' + gkey + '"]');
        if (!block) return;
        var wasOpen = block.classList.contains('is-expanded');
        _hideFlyout(true);
        _setOpenGroup(wasOpen ? null : gkey, true, true);
    }

    // ── 5. 可调整宽度的侧边栏（触控设备跳过绑定） ──
    // 绑定桌面端侧边栏右缘拖拽调宽与双击复位事件
    function _bindResizeHandle(sidebar) {
        if (_isCoarsePointer()) return;
        var handle = sidebar.querySelector('#sidebarResizeHandle');
        if (!handle || handle.__resizeBound) return;
        handle.__resizeBound = true;

        var badge = sidebar.querySelector('#sidebarWidthBadge');
        var startX = 0;
        var startW = DEFAULT_WIDTH;

        // 实时刷新拖拽过程中的像素宽度提示标签
        function updateBadge(w) {
            if (!badge) return;
            badge.textContent = w + 'px';
            var rect = sidebar.getBoundingClientRect();
            badge.style.left = Math.round(rect.right + 10) + 'px';
        }

        handle.addEventListener('pointerdown', function(e) {
            if (e.button !== 0) return;
            if (sidebar.classList.contains('sidebar-collapsed')) return;
            e.preventDefault();
            _hideFlyout(true);
            _isResizing = true;
            startX = e.clientX;
            startW = Math.round(sidebar.getBoundingClientRect().width);
            sidebar.classList.add('is-resizing');
            document.body.classList.add('sidebar-resizing');
            updateBadge(startW);
            try { handle.setPointerCapture(e.pointerId); } catch (err) {}
        });

        handle.addEventListener('pointermove', function(e) {
            if (!_isResizing) return;
            var rawW = Math.round(startW + (e.clientX - startX));
            var clamped = Math.max(MIN_WIDTH, Math.min(MAX_WIDTH, rawW));
            _savedWidth = clamped;
            sidebar.style.width = clamped + 'px';
            sidebar.style.minWidth = clamped + 'px';
            updateBadge(clamped);
        });

        // 结束拖拽调宽、释放指针捕获并持久化最终宽度
        function finishResize(e) {
            if (!_isResizing) return;
            _isResizing = false;
            sidebar.classList.remove('is-resizing');
            document.body.classList.remove('sidebar-resizing');
            try { handle.releasePointerCapture(e.pointerId); } catch (err) {}
            _lsSet(LS_WIDTH, String(_savedWidth));
            _syncSidebarCapsule(false);
        }

        handle.addEventListener('pointerup', finishResize);
        handle.addEventListener('pointercancel', finishResize);

        // 双击调宽手柄恢复默认 224px
        handle.addEventListener('dblclick', function(e) {
            if (sidebar.classList.contains('sidebar-collapsed')) return;
            e.preventDefault();
            _savedWidth = DEFAULT_WIDTH;
            _lsRemove(LS_WIDTH);
            _applyWidth(sidebar, DEFAULT_WIDTH, true);
            _scheduleCapsuleSettle(335, false);
        });
    }

    // ── 6. 菜单拖拽排序（分组级 + 子菜单项级 + 底部工具项级） ──
    // 读取当前侧边栏 DOM 中分组、子项与底部工具项的排序快照
    function _readCurrentOrder(sidebar) {
        var order = { groups: [], items: {}, utilities: [] };
        if (!sidebar) return order;
        sidebar.querySelectorAll('#sidebarGroupsContainer > .sidebar-group-block').forEach(function(block) {
            var gkey = block.getAttribute('data-group');
            if (!gkey) return;
            order.groups.push(gkey);
            order.items[gkey] = [];
            block.querySelectorAll('.sidebar-group-body-inner > .sidebar-menu-item').forEach(function(btn) {
                var p = btn.getAttribute('data-page');
                if (p) order.items[gkey].push(p);
            });
        });
        sidebar.querySelectorAll('#sidebarUtilityList > .sidebar-menu-item').forEach(function(btn) {
            var p = btn.getAttribute('data-page');
            if (p) order.utilities.push(p);
        });
        return order;
    }

    // 比较两份菜单排序快照是否完全一致
    function _ordersEqual(a, b) {
        if (!a || !b) return true;
        return JSON.stringify(a) === JSON.stringify(b);
    }

    // 根据当前排序与默认排序的差异更新重置按钮显示标记
    function _updateCustomOrderFlag(sidebar) {
        if (!sidebar || !_defaultOrder) return;
        var current = _readCurrentOrder(sidebar);
        sidebar.classList.toggle('has-custom-order', !_ordersEqual(current, _defaultOrder));
    }

    // 将指定的排序快照原位应用到真实侧边栏 DOM 节点
    function _applyOrder(sidebar, order) {
        if (!sidebar || !order) return;
        var groupsContainer = sidebar.querySelector('#sidebarGroupsContainer');
        if (groupsContainer && Array.isArray(order.groups)) {
            order.groups.forEach(function(gkey) {
                var block = groupsContainer.querySelector(':scope > .sidebar-group-block[data-group="' + gkey + '"]');
                if (block) groupsContainer.appendChild(block);
            });
        }
        if (order.items && typeof order.items === 'object') {
            Object.keys(order.items).forEach(function(gkey) {
                var inner = sidebar.querySelector('.sidebar-group-body-inner[data-group-items="' + gkey + '"]');
                var pages = order.items[gkey];
                if (!inner || !Array.isArray(pages)) return;
                pages.forEach(function(pageKey) {
                    var btn = inner.querySelector(':scope > .sidebar-menu-item[data-page="' + pageKey + '"]');
                    if (btn) inner.appendChild(btn);
                });
            });
        }
        var utilList = sidebar.querySelector('#sidebarUtilityList');
        if (utilList && Array.isArray(order.utilities)) {
            order.utilities.forEach(function(pageKey) {
                var btn = utilList.querySelector(':scope > .sidebar-menu-item[data-page="' + pageKey + '"]');
                if (btn) utilList.appendChild(btn);
            });
        }
        _updateCustomOrderFlag(sidebar);
    }

    // 持久化当前菜单排序并在恢复默认时清理存储键
    function _saveOrder(sidebar) {
        var order = _readCurrentOrder(sidebar);
        if (_defaultOrder && _ordersEqual(order, _defaultOrder)) {
            _lsRemove(LS_ORDER);
        } else {
            _lsSet(LS_ORDER, JSON.stringify(order));
        }
        _updateCustomOrderFlag(sidebar);
    }

    // 清理拖拽排序过程中的插入线与半透明状态类
    function _clearDragIndicators(sidebar) {
        if (!sidebar) return;
        sidebar.querySelectorAll('.drag-over-before, .drag-over-after, .is-dragging').forEach(function(el) {
            el.classList.remove('drag-over-before', 'drag-over-after', 'is-dragging');
        });
    }

    // 绑定桌面端原生 HTML5 拖拽排序事件（触控设备跳过）
    function _bindDragAndDrop(sidebar) {
        if (_isCoarsePointer() || sidebar.__dndBound) return;
        sidebar.__dndBound = true;

        var currentDropTarget = null;
        var dropBefore = true;

        sidebar.addEventListener('dragstart', function(e) {
            if (_isDrawerMode() || _getViewportMode() === 'tablet-landscape') return;
            // 优先识别子菜单项/底部工具项，避免误触外层分组块拖拽
            var menuItem = e.target && e.target.closest ? e.target.closest('.sidebar-menu-item') : null;
            if (menuItem && sidebar.contains(menuItem)) {
                e.stopPropagation();
                var isUtil = menuItem.getAttribute('data-utility') === 'true';
                _dragState = {
                    type: isUtil ? 'utility' : 'item',
                    el: menuItem,
                    groupKey: isUtil ? '__utility__' : (menuItem.getAttribute('data-group') || ''),
                };
            } else {
                var block = e.target && e.target.closest ? e.target.closest('.sidebar-group-block') : null;
                if (!block || !sidebar.contains(block)) return;
                // 在分组子项区内部拖拽时不启动分组块拖拽
                if (e.target.closest('.sidebar-group-body')) return;
                _dragState = {
                    type: 'group',
                    el: block,
                    groupKey: block.getAttribute('data-group') || '',
                };
            }

            _hideFlyout(true);
            if (e.dataTransfer) {
                e.dataTransfer.effectAllowed = 'move';
                try {
                    e.dataTransfer.setData('text/plain', _dragState.type + ':' + (_dragState.el.getAttribute('data-page') || _dragState.groupKey));
                } catch (err) {}
            }
            var dragEl = _dragState.el;
            window.requestAnimationFrame(function() {
                if (dragEl) dragEl.classList.add('is-dragging');
            });
        });

        sidebar.addEventListener('dragover', function(e) {
            if (!_dragState) return;
            var target = null;
            if (_dragState.type === 'group') {
                target = e.target && e.target.closest ? e.target.closest('.sidebar-group-block') : null;
            } else if (_dragState.type === 'item') {
                target = e.target && e.target.closest ? e.target.closest('.sidebar-menu-item:not(.sidebar-utility-item)') : null;
                if (target && target.getAttribute('data-group') !== _dragState.groupKey) target = null;
            } else if (_dragState.type === 'utility') {
                target = e.target && e.target.closest ? e.target.closest('.sidebar-menu-item.sidebar-utility-item') : null;
            }

            if (!target || target === _dragState.el || !sidebar.contains(target)) {
                if (currentDropTarget) {
                    currentDropTarget.classList.remove('drag-over-before', 'drag-over-after');
                    currentDropTarget = null;
                }
                return;
            }

            e.preventDefault();
            if (e.dataTransfer) e.dataTransfer.dropEffect = 'move';

            var rect = target.getBoundingClientRect();
            var before = e.clientY < (rect.top + rect.height / 2);

            if (currentDropTarget && currentDropTarget !== target) {
                currentDropTarget.classList.remove('drag-over-before', 'drag-over-after');
            }
            currentDropTarget = target;
            dropBefore = before;
            target.classList.toggle('drag-over-before', before);
            target.classList.toggle('drag-over-after', !before);
        });

        sidebar.addEventListener('drop', function(e) {
            if (!_dragState || !currentDropTarget) return;
            e.preventDefault();
            var dragEl = _dragState.el;
            var target = currentDropTarget;
            var parent = target.parentNode;
            if (parent && dragEl !== target) {
                // 原位移动真实 DOM 节点，100% 保留 NiceGUI/Vue 点击绑定
                parent.insertBefore(dragEl, dropBefore ? target : target.nextSibling);
                _saveOrder(sidebar);
                _syncSidebarCapsule(true);
            }
            _clearDragIndicators(sidebar);
            currentDropTarget = null;
            _dragState = null;
            _lastDragEndAt = Date.now();
        });

        sidebar.addEventListener('dragend', function() {
            _clearDragIndicators(sidebar);
            currentDropTarget = null;
            _dragState = null;
            _lastDragEndAt = Date.now();
        });
    }

    // ── Sidebar 总装初始化（幂等，自动恢复持久化状态） ──
    function _initSidebar(forceRebind) {
        var sidebar = _getSidebar();
        if (!sidebar) return false;
        var scrollBody = _getScrollBody(sidebar);
        if (!scrollBody) return false;

        // 记录默认 DOM 排序（仅首次）
        if (!_defaultOrder || forceRebind) {
            _defaultOrder = _readCurrentOrder(sidebar);
        }

        // 1. 恢复自定义拖拽排序
        var savedOrderRaw = _lsGet(LS_ORDER);
        if (savedOrderRaw) {
            try {
                _applyOrder(sidebar, JSON.parse(savedOrderRaw));
            } catch (e) {}
        } else {
            _updateCustomOrderFlag(sidebar);
        }

        // 2. 恢复自定义宽度
        var savedW = parseInt(_lsGet(LS_WIDTH), 10);
        if (!isNaN(savedW) && savedW >= MIN_WIDTH && savedW <= MAX_WIDTH) {
            _savedWidth = savedW;
        } else {
            _savedWidth = DEFAULT_WIDTH;
        }

        // 3. 恢复折叠态（抽屉模式下临时保持展开文字态，不覆写桌面持久化偏好）
        var savedCollapsed = _lsGet(LS_COLLAPSED) === '1';
        _setCollapsed(savedCollapsed, false, false);

        // 同步视口模式标记
        _lastViewportMode = _syncViewportClasses();

        // 4. 恢复手风琴展开分组（确保当前激活页所属分组优先可见）
        var activeEl = scrollBody.querySelector('.sidebar-menu-item.sidebar-menu-active');
        var activeBlock = activeEl ? activeEl.closest('.sidebar-group-block') : null;
        var savedGroup = _lsGet(LS_OPEN_GROUP);
        if (savedGroup === '__none__') {
            _setOpenGroup(null, false, false);
        } else if (savedGroup && sidebar.querySelector('.sidebar-group-block[data-group="' + savedGroup + '"]')) {
            _setOpenGroup(savedGroup, false, false);
        } else if (activeBlock) {
            _setOpenGroup(activeBlock.getAttribute('data-group'), false, false);
        }
        if (activeEl) {
            _syncBottomNavActive(activeEl.getAttribute('data-page'));
        }

        // 5. 绑定事件（幂等防重复）
        if (!sidebar.__v3Bound) {
            sidebar.__v3Bound = true;

            // 点击手风琴分组头 / 折叠按钮 / 重置排序按钮 / 抽屉关闭按钮 / 抽屉菜单项自动收起
            sidebar.addEventListener('click', function(e) {
                if (Date.now() - _lastDragEndAt < 180) {
                    e.preventDefault();
                    e.stopPropagation();
                    return;
                }
                var drawerCloseBtn = _closest(e.target, '#sidebarDrawerCloseBtn');
                if (drawerCloseBtn) {
                    e.preventDefault();
                    window.sidebarCtrl.closeDrawer();
                    return;
                }
                var collapseBtn = _closest(e.target, '#sidebarCollapseBtn');
                if (collapseBtn) {
                    e.preventDefault();
                    window.sidebarCtrl.toggleCollapse();
                    return;
                }
                var resetBtn = _closest(e.target, '#sidebarResetOrderBtn');
                if (resetBtn) {
                    e.preventDefault();
                    window.sidebarCtrl.resetOrder();
                    return;
                }
                var hdr = _closest(e.target, '.sidebar-group-header');
                if (hdr) {
                    e.preventDefault();
                    if (!_isDrawerMode() && sidebar.classList.contains('sidebar-collapsed')) {
                        _openFlyoutForHeader(hdr);
                    } else {
                        _toggleGroup(hdr.getAttribute('data-group'));
                    }
                    return;
                }
                var menuBtn = _closest(e.target, '.sidebar-menu-item');
                if (menuBtn && _isDrawerMode()) {
                    // 抽屉模式下点击菜单项立即归零开启时间戳并同步收起抽屉（不阻塞 NiceGUI 按钮事件）
                    var targetPg = menuBtn.getAttribute('data-page');
                    if (targetPg) _syncBottomNavActive(targetPg);
                    _markClientNavStart();
                    window.sidebarCtrl.closeDrawer();
                }
            });

            // 键盘可访问性（Enter/Space 切换手风琴）
            sidebar.addEventListener('keydown', function(e) {
                if (e.key !== 'Enter' && e.key !== ' ') return;
                var hdr = _closest(e.target, '.sidebar-group-header');
                if (!hdr) return;
                e.preventDefault();
                if (sidebar.classList.contains('sidebar-collapsed')) {
                    _openFlyoutForHeader(hdr);
                } else {
                    _toggleGroup(hdr.getAttribute('data-group'));
                }
            });

            // 悬浮二级导航（仅桌面指针设备生效，触控/抽屉模式零 DOM 扫描开销）
            if (!_isCoarsePointer()) {
                sidebar.addEventListener('mouseover', function(e) {
                    if (_isDrawerMode()) return;
                    var hdr = _closest(e.target, '.sidebar-group-header');
                    if (hdr && sidebar.contains(hdr)) {
                        _openFlyoutForHeader(hdr);
                        return;
                    }
                    if (sidebar.classList.contains('sidebar-collapsed')) {
                        var utilBtn = _closest(e.target, '.sidebar-utility-item');
                        if (utilBtn) {
                            _hideFlyout(false);
                            _showTooltip(utilBtn, utilBtn.getAttribute('data-label'));
                            return;
                        }
                        var colBtn = _closest(e.target, '#sidebarCollapseBtn');
                        if (colBtn) {
                            _hideFlyout(false);
                            _showTooltip(colBtn, '展开菜单');
                            return;
                        }
                    }
                });

                sidebar.addEventListener('mouseout', function(e) {
                    if (_isDrawerMode()) return;
                    var fromHdr = _closest(e.target, '.sidebar-group-header');
                    if (fromHdr) {
                        var toEl = e.relatedTarget;
                        if (!toEl || (!fromHdr.contains(toEl) && !(_flyoutEl && _flyoutEl.contains(toEl)))) {
                            _scheduleFlyoutHide(180);
                        }
                    }
                    var fromUtil = _closest(e.target, '.sidebar-utility-item, #sidebarCollapseBtn');
                    if (fromUtil && (!e.relatedTarget || !fromUtil.contains(e.relatedTarget))) {
                        _hideTooltip();
                    }
                });
            }

            // 监听手风琴展开/收起过渡结束，精准校准胶囊位置
            sidebar.addEventListener('transitionend', function(e) {
                if (e.propertyName === 'grid-template-rows' || e.propertyName === 'width') {
                    _syncSidebarCapsule(false);
                }
            });
        }

        // 滚动主体滚动时隐藏悬浮面板（按 scrollBody 幂等绑定，兼容多账套切角色重建侧栏 DOM）
        if (!scrollBody.__scrollBound) {
            scrollBody.__scrollBound = true;
            scrollBody.addEventListener('scroll', function() {
                if (_flyoutEl && _flyoutEl.classList.contains('is-open')) {
                    _hideFlyout(false);
                }
            }, { passive: true });
        }

        _bindResizeHandle(sidebar);
        _bindDragAndDrop(sidebar);

        // 首次精准同步滑动胶囊
        _syncSidebarCapsule(false);
        return true;
    }

    // ── 全局点击外部关闭悬浮二级菜单 ──
    document.addEventListener('pointerdown', function(e) {
        if (!_flyoutEl || !_flyoutEl.classList.contains('is-open')) return;
        var sidebar = _getSidebar();
        if (_flyoutEl.contains(e.target)) return;
        if (sidebar && sidebar.contains(e.target) && _closest(e.target, '.sidebar-group-header')) return;
        _hideFlyout(false);
    }, { passive: true });

    // ── 对外暴露 Sidebar 控制器 ──
    window.sidebarCtrl = {
        // 初始化侧边栏交互状态与持久化偏好
        init: function(force) {
            return _initSidebar(Boolean(force));
        },
        // 同步侧边栏、底栏与顶部标签页的当前激活页面状态，并清理切页遗留浮层/光斑与软键盘残留类
        setActiveItem: function(pageKey) {
            if (!pageKey) return;
            var canonical = _resolveSidebarPage(pageKey);
            _hideFlyout(true);
            if (_activeTiltCard) {
                _resetKpiCard(_activeTiltCard);
                _activeTiltCard = null;
            }
            // 若聚焦输入框已被 SPA 清空移除，立即解除软键盘隐藏底栏状态
            if (!_isTextInputFocused() && document.body) {
                document.body.classList.remove('ios-keyboard-open');
            }
            _syncVisualViewport();

            var sidebar = _getSidebar();
            document.querySelectorAll('.sidebar-menu-item').forEach(function(el) {
                el.classList.remove('sidebar-menu-active');
            });
            var activeEl = sidebar ? sidebar.querySelector('.sidebar-menu-item[data-page="' + canonical + '"]') : null;
            if (activeEl) {
                activeEl.classList.add('sidebar-menu-active');
                // 展开态下若目标页面所属分组正收起，自动平滑展开该手风琴分组
                var ownerBlock = activeEl.closest('.sidebar-group-block');
                if (sidebar && ownerBlock && !sidebar.classList.contains('sidebar-collapsed') && !ownerBlock.classList.contains('is-expanded')) {
                    _setOpenGroup(ownerBlock.getAttribute('data-group'), true, true);
                    _syncBottomNavActive(canonical);
                    _scrollActiveTabIntoView();
                    return;
                }
            }
            _syncBottomNavActive(canonical);
            _syncSidebarCapsule(true);
            _scrollActiveTabIntoView();
        },
        // 切换桌面端侧边栏展开/折叠模式
        toggleCollapse: function() {
            var sidebar = _getSidebar();
            if (!sidebar || _isDrawerMode()) return;
            _setCollapsed(!sidebar.classList.contains('sidebar-collapsed'), true, true);
        },
        // 一键恢复侧边栏默认分组与子项排序
        resetOrder: function() {
            var sidebar = _getSidebar();
            if (!sidebar || !_defaultOrder) return;
            _applyOrder(sidebar, _defaultOrder);
            _lsRemove(LS_ORDER);
            _updateCustomOrderFlag(sidebar);
            _syncSidebarCapsule(true);
        },
        // 移动端/竖屏平板打开侧边抽屉并锁定背景滚动
        openDrawer: function() {
            if (!_isDrawerMode()) return;
            _bindDrawerOverlay();
            var overlay = _getOverlay();
            var drawer = _getDrawer();
            if (!drawer) return;
            _hideFlyout(true);
            drawer.classList.remove('sidebar-collapsed');
            drawer.style.width = '';
            drawer.style.minWidth = '';
            // 打开抽屉时确保当前激活页面所属分组处于展开态
            var activeEl = drawer.querySelector('.sidebar-menu-item.sidebar-menu-active');
            var ownerBlock = activeEl ? activeEl.closest('.sidebar-group-block') : null;
            if (ownerBlock && !ownerBlock.classList.contains('is-expanded')) {
                _setOpenGroup(ownerBlock.getAttribute('data-group'), false, false);
            }
            if (overlay) {
                overlay.classList.add('active');
                overlay.setAttribute('aria-hidden', 'false');
            }
            drawer.classList.add('open', 'is-drawer-open');
            var now = Date.now();
            _lastDrawerOpenAt = now;
            // 仅当打开抽屉前已有尚未回包的前端导航请求时，记录待消费的过期序号，绝不误吞新导航关闭
            if (_inflightClientNavSeq > 0 && (now - _inflightClientNavAt) < 1500) {
                _pendingNavSeqBeforeDrawer = _inflightClientNavSeq;
            } else {
                _pendingNavSeqBeforeDrawer = 0;
            }
            if (document.documentElement && document.documentElement.style) {
                document.documentElement.style.overflow = 'hidden';
            }
            if (document.body) {
                document.body.classList.add('drawer-open');
                document.body.style.overflow = 'hidden';
            }
            var ham = document.querySelector('.hamburger-btn');
            if (ham) ham.setAttribute('aria-expanded', 'true');
            _syncVisualViewport();
        },
        // 关闭侧边抽屉并仅在抽屉曾打开且无活动模态弹窗时恢复背景滚动（防止旋转破坏 .q-dialog 锁）
        closeDrawer: function(opts) {
            if (opts && opts.fromNav) {
                _inflightClientNavSeq = 0;
                _inflightClientNavAt = 0;
                if (_pendingNavSeqBeforeDrawer > 0 && (Date.now() - _lastDrawerOpenAt) < 400) {
                    _pendingNavSeqBeforeDrawer = 0;
                    return;
                }
            }
            _lastDrawerOpenAt = 0;
            _pendingNavSeqBeforeDrawer = 0;
            var overlay = _getOverlay();
            var drawer = _getDrawer();
            var wasOpen = Boolean(
                (drawer && (drawer.classList.contains('open') || drawer.classList.contains('is-drawer-open'))) ||
                (document.body && document.body.classList.contains('drawer-open'))
            );
            if (overlay) {
                overlay.classList.remove('active');
                overlay.setAttribute('aria-hidden', 'true');
            }
            if (drawer) {
                drawer.classList.remove('open', 'is-drawer-open');
            }
            if (document.body) {
                document.body.classList.remove('drawer-open');
            }
            if (wasOpen && !_hasOpenDialog()) {
                if (document.documentElement && document.documentElement.style) {
                    document.documentElement.style.overflow = '';
                }
                if (document.body) {
                    document.body.style.overflow = '';
                }
            }
            var ham = document.querySelector('.hamburger-btn');
            if (ham) ham.setAttribute('aria-expanded', 'false');
            _syncVisualViewport();
        },
        // 切换移动端侧边抽屉的开/关状态
        toggleDrawer: function() {
            var drawer = _getDrawer();
            if (drawer && drawer.classList.contains('open')) {
                window.sidebarCtrl.closeDrawer();
            } else {
                window.sidebarCtrl.openDrawer();
            }
        }
    };

    // ── 对外暴露响应式壳层控制器（视口切换 / 抽屉复位 / 全局 ECharts 自适应） ──
    // 响应视口变化或屏幕旋转，复位抽屉/侧栏模式并调度全局 ECharts 重绘
    function _syncResponsiveLayout(isOrientationChange) {
        var prevMode = _lastViewportMode;
        var mode = _syncViewportClasses();
        var modeChanged = prevMode !== null && prevMode !== mode;
        _lastViewportMode = mode;

        _hideFlyout(true);
        if (isOrientationChange || modeChanged || !_isDrawerMode()) {
            window.sidebarCtrl.closeDrawer();
        }

        var sidebar = _getSidebar();
        if (sidebar) {
            if (_isDrawerMode()) {
                sidebar.classList.remove('sidebar-collapsed');
                sidebar.style.width = '';
                sidebar.style.minWidth = '';
            } else {
                var savedCollapsed = _lsGet(LS_COLLAPSED) === '1';
                _setCollapsed(savedCollapsed, false, false);
            }
            _syncSidebarCapsule(false);
        }

        _scheduleChartResize(isOrientationChange ? 150 : 110, Boolean(isOrientationChange || modeChanged));
    }

    // 对外挂载响应式壳层与图表自适应调度接口
    window.nivoResponsive = {
        getMode: _getViewportMode,
        isDrawerMode: _isDrawerMode,
        resizeAllCharts: _resizeAllCharts,
        scheduleChartResize: _scheduleChartResize,
        syncLayout: _syncResponsiveLayout,
        resetScroll: _resetScrollTop
    };

    // ── SPA 浏览器历史与地址栏路由器（支持 Back/Forward、Android 物理返回键与 F5 精确保页） ──
    // 解析当前浏览器地址栏中的 page 与 subtab 查询参数（纯 ES5，兼容旧内核）
    function _parseLocationRoute() {
        var search = (window.location && window.location.search) ? window.location.search.replace(/^\?/, '') : '';
        var result = { page: 'dashboard', subtab: '' };
        if (!search) return result;
        var pairs = search.split('&');
        for (var i = 0; i < pairs.length; i++) {
            var kv = pairs[i].split('=');
            var k = '';
            try { k = decodeURIComponent(kv[0] || ''); } catch (e1) { k = kv[0] || ''; }
            var v = '';
            try { v = decodeURIComponent((kv[1] || '').replace(/\+/g, ' ')); } catch (e2) { v = kv[1] || ''; }
            if (k === 'page' && v) result.page = v;
            if (k === 'subtab' && v) result.subtab = v;
        }
        return result;
    }

    // 按页面标识与可选子标签拼装规范化 SPA 地址栏路径
    function _buildRouteUrl(page, subtab) {
        var p = String(page || 'dashboard');
        var st = String(subtab || '');
        if (p === 'dashboard' && !st) return '/';
        var url = '/?page=' + encodeURIComponent(p);
        if (st) url += '&subtab=' + encodeURIComponent(st);
        return url;
    }

    // 将当前 SPA 路由状态同步写入浏览器 History 栈并自动去重
    function _syncRouterUrl(page, subtab, replace) {
        if (!window.history || typeof window.history.pushState !== 'function') return;
        var p = String(page || 'dashboard');
        var st = String(subtab || '');
        var targetUrl = _buildRouteUrl(p, st);
        var curUrl = (window.location.pathname || '/') + (window.location.search || '');
        var stateObj = { page: p, subtab: st };
        try {
            if (replace) {
                window.history.replaceState(stateObj, '', targetUrl);
            } else if (targetUrl !== curUrl) {
                window.history.pushState(stateObj, '', targetUrl);
            } else {
                window.history.replaceState(stateObj, '', targetUrl);
            }
        } catch (e) {}
    }

    // 对外挂载 SPA 地址栏与浏览器历史同步控制器
    window.nivoRouter = {
        // 同步页面与子标签至浏览器地址栏及 History 历史记录
        syncUrl: function(page, subtab, replace) {
            _syncRouterUrl(page, subtab, Boolean(replace));
        },
        // 解析当前地址栏携带的页面与子标签路由参数
        parseLocation: _parseLocationRoute
    };

    // ── 凭证录入表格全局交互引擎（置于全局 script.js，杜绝 SPA 切页后 v5collectEntries 未定义） ──
    // 判断 DOM 容器当前是否处于可视渲染态（兼容手机端隐藏表体但父卡片容器可见的场景）
    function _isElVisible(el) {
        if (!el) return false;
        if (el.offsetParent !== null) return true;
        try {
            var rects = el.getClientRects();
            return Boolean(rects && rects.length > 0);
        } catch (e) {
            return false;
        }
    }

    // 查找当前页面或弹窗中可见的凭证录入表格节点（优先按可见 .vc-editor-root 定位，杜绝手机端错写隐藏保活录入页）
    function _getActiveVcTable() {
        var dlgRoots = document.querySelectorAll('.q-dialog .vc-editor-root');
        for (var d = dlgRoots.length - 1; d >= 0; d--) {
            if (_isElVisible(dlgRoots[d])) {
                var dlgT = dlgRoots[d].querySelector('#vcTable');
                if (dlgT) return dlgT;
            }
        }
        var roots = document.querySelectorAll('.vc-editor-root');
        for (var r = roots.length - 1; r >= 0; r--) {
            if (_isElVisible(roots[r])) {
                var rootT = roots[r].querySelector('#vcTable');
                if (rootT) return rootT;
            }
        }
        var dlgTable = document.querySelector('.q-dialog #vcTable');
        if (dlgTable && dlgTable.offsetParent !== null) return dlgTable;
        var tables = document.querySelectorAll('#vcTable');
        for (var i = tables.length - 1; i >= 0; i--) {
            if (tables[i].offsetParent !== null) return tables[i];
        }
        return tables.length ? tables[tables.length - 1] : null;
    }

    // 转义 HTML 属性特殊字符，防止凭证摘要注入破坏表格模板
    function _escHtmlAttr(str) {
        return String(str == null ? '' : str)
            .replace(/&/g, '&amp;')
            .replace(/"/g, '&quot;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;');
    }

    // 实时重算凭证分录表格的借贷方合计金额、行序号与借贷平衡提示
    window.v5calcTotals = function(scopeTable) {
        var table = scopeTable || _getActiveVcTable();
        if (!table) return;
        var rows = table.querySelectorAll('tbody tr');
        var tDr = 0, tCr = 0;
        rows.forEach(function(row, idx) {
            var drEl = row.querySelector('[name$="_dr"]');
            var crEl = row.querySelector('[name$="_cr"]');
            var dr = parseFloat(drEl ? drEl.value : 0) || 0;
            var cr = parseFloat(crEl ? crEl.value : 0) || 0;
            tDr += dr;
            tCr += cr;
            var seqTd = row.querySelector('.vctd-seq');
            if (seqTd) seqTd.textContent = idx + 1;
        });
        var drTot = table.querySelector('#vcDrTotal');
        var crTot = table.querySelector('#vcCrTotal');
        var balEl = table.querySelector('#vcBalance');
        if (drTot) drTot.textContent = '¥' + tDr.toFixed(2);
        if (crTot) crTot.textContent = '¥' + tCr.toFixed(2);
        if (balEl) {
            var diff = Math.abs(tDr - tCr);
            if (tDr === 0 && tCr === 0) {
                balEl.textContent = '请填写借贷分录';
                balEl.className = 'vc-balance-ok';
            } else if (diff < 0.01) {
                balEl.textContent = '借贷平衡';
                balEl.className = 'vc-balance-ok';
            } else {
                balEl.textContent = '借贷不平衡（差额 ¥' + diff.toFixed(2) + '）';
                balEl.className = 'vc-balance-bad';
            }
        }
    };

    // 删除指定凭证分录行（至少保留两行）并重新汇总借贷平衡
    window.v5delRow = function(btn) {
        var row = btn && btn.closest ? btn.closest('tr') : null;
        var tbody = row ? row.closest('tbody') : null;
        var table = row ? row.closest('table') : null;
        if (tbody && tbody.querySelectorAll('tr').length > 2) {
            row.remove();
            window.v5calcTotals(table);
        }
    };

    // 向当前凭证录入表格末尾追加一行空白分录
    window.v5addRow = function(acctOpts) {
        var table = _getActiveVcTable();
        var tbody = table ? table.querySelector('tbody') : document.getElementById('vcBody');
        if (!tbody) return;
        var idx = tbody.querySelectorAll('tr').length;
        var tr = document.createElement('tr');
        tr.innerHTML =
            '<td class="vctd vctd-seq">' + (idx + 1) + '</td>' +
            '<td class="vctd vctd-summary"><input type="text" class="vctd-inp" name="r' + idx + '_summ" placeholder="摘要" /></td>' +
            '<td class="vctd vctd-acct"><select class="vctd-sel" name="r' + idx + '_acct">' + (acctOpts || '') + '</select></td>' +
            '<td class="vctd vctd-debit"><input type="number" class="vctd-inp vctd-num" name="r' + idx + '_dr" placeholder="0.00" step="0.01" min="0" /></td>' +
            '<td class="vctd vctd-credit"><input type="number" class="vctd-inp vctd-num" name="r' + idx + '_cr" placeholder="0.00" step="0.01" min="0" /></td>' +
            '<td class="vctd vctd-op"><button type="button" class="vctd-del-btn" onclick="v5delRow(this)">&times;</button></td>';
        tbody.appendChild(tr);
        window.v5calcTotals(table);
    };

    // 按模板或待编辑分录列表重建整个凭证录入表格内容
    window.v5rebuildTable = function(acctOpts, entries) {
        var table = _getActiveVcTable();
        var tbody = table ? table.querySelector('tbody') : document.getElementById('vcBody');
        if (!tbody) return;
        tbody.innerHTML = '';
        (entries || []).forEach(function(e, idx) {
            var code = _escHtmlAttr(e.acct_code || '');
            var sel = code
                ? String(acctOpts || '').replace('value="' + code + '"', 'value="' + code + '" selected')
                : String(acctOpts || '');
            var tr = document.createElement('tr');
            tr.innerHTML =
                '<td class="vctd vctd-seq">' + (idx + 1) + '</td>' +
                '<td class="vctd vctd-summary"><input type="text" class="vctd-inp" name="r' + idx + '_summ" value="' + _escHtmlAttr(e.summary || '') + '" placeholder="摘要" /></td>' +
                '<td class="vctd vctd-acct"><select class="vctd-sel" name="r' + idx + '_acct">' + sel + '</select></td>' +
                '<td class="vctd vctd-debit"><input type="number" class="vctd-inp vctd-num" name="r' + idx + '_dr" value="' + _escHtmlAttr(e.debit || '') + '" placeholder="0.00" step="0.01" min="0" /></td>' +
                '<td class="vctd vctd-credit"><input type="number" class="vctd-inp vctd-num" name="r' + idx + '_cr" value="' + _escHtmlAttr(e.credit || '') + '" placeholder="0.00" step="0.01" min="0" /></td>' +
                '<td class="vctd vctd-op"><button type="button" class="vctd-del-btn" onclick="v5delRow(this)">&times;</button></td>';
            tbody.appendChild(tr);
        });
        window.v5calcTotals(table);
    };

    // 采集当前凭证录入表格中的所有分录数据并序列化为 JSON 字符串
    window.v5collectEntries = function() {
        var table = _getActiveVcTable();
        if (!table) return JSON.stringify([]);
        var rows = table.querySelectorAll('tbody tr');
        var entries = [];
        rows.forEach(function(row) {
            var summEl = row.querySelector('[name$="_summ"]');
            var acctEl = row.querySelector('[name$="_acct"]');
            var drEl = row.querySelector('[name$="_dr"]');
            var crEl = row.querySelector('[name$="_cr"]');
            entries.push({
                summary: summEl ? summEl.value : '',
                acct_code: acctEl ? acctEl.value : '',
                debit: parseFloat(drEl ? drEl.value : 0) || 0,
                credit: parseFloat(crEl ? crEl.value : 0) || 0,
            });
        });
        return JSON.stringify(entries);
    };

    // 事件委托：任意动态挂载的凭证分录行输入金额时即时重算借贷合计与平衡状态
    document.addEventListener('input', function(e) {
        var inp = e.target && e.target.closest ? e.target.closest('.vctd-num') : null;
        if (!inp) return;
        var table = inp.closest('table');
        if (table && table.id === 'vcTable') {
            window.v5calcTotals(table);
        }
    });

    // ── KPI 卡片克制光标光斑 + 边框提亮 + ≤2.2° 轻微 3D 倾斜（触控设备自动跳过） ──
    var _activeTiltCard = null;
    var _tiltRaf = null;
    var _pendingEvt = null;

    // 按当前指针坐标在动画帧中更新桌面 KPI 卡片光斑坐标与微倾变换
    function _applyKpiTilt() {
        _tiltRaf = null;
        if (!_pendingEvt || !_activeTiltCard) return;
        var card = _activeTiltCard;
        if (document.body && !document.body.contains(card)) {
            _activeTiltCard = null;
            return;
        }
        var rect = card.getBoundingClientRect();
        if (!rect.width || !rect.height) return;

        var x = _pendingEvt.clientX - rect.left;
        var y = _pendingEvt.clientY - rect.top;
        card.style.setProperty('--mx', x.toFixed(1) + 'px');
        card.style.setProperty('--my', y.toFixed(1) + 'px');

        if (!REDUCED_MOTION) {
            var nx = ((x / rect.width) - 0.5) * 2;
            var ny = ((y / rect.height) - 0.5) * 2;
            var maxTilt = 2.2;
            var rx = (-ny * maxTilt).toFixed(2);
            var ry = (nx * maxTilt).toFixed(2);
            card.classList.add('is-tilting');
            card.style.transform = 'perspective(820px) rotateX(' + rx + 'deg) rotateY(' + ry + 'deg) translateY(-2px)';
        }
    }

    // 复位指定 KPI 卡片的 3D 倾斜样式
    function _resetKpiCard(card) {
        if (!card) return;
        card.classList.remove('is-tilting');
        card.style.transform = '';
    }

    if (!_isCoarsePointer() && !REDUCED_MOTION) {
        document.addEventListener('pointermove', function(e) {
            if (e.pointerType === 'touch' || _getViewportMode() !== 'desktop') return;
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
    }

    // ── 纯前端 0ms 即时委托：汉堡按钮开关抽屉 & 底部导航点击即时收起抽屉（杜绝高负载 WebSocket 延迟） ──
    document.addEventListener('click', function(e) {
        var ham = _closest(e.target, '.hamburger-btn');
        if (ham) {
            e.preventDefault();
            e.stopPropagation();
            window.sidebarCtrl.toggleDrawer();
            return;
        }
        var navBtn = _closest(e.target, '#bottomNav .bottom-nav-item');
        if (navBtn) {
            var pg = navBtn.getAttribute('data-page');
            if (pg) _syncBottomNavActive(pg);
            _markClientNavStart();
            window.sidebarCtrl.closeDrawer();
        }
    });

    // ── Ctrl+K / ⌘K 聚焦快捷搜索 + Esc 关闭浮层与移动抽屉 ──
    document.addEventListener('keydown', function(e) {
        if ((e.ctrlKey || e.metaKey) && !e.shiftKey && e.key && e.key.toLowerCase() === 'k') {
            var inp = document.querySelector('.header-search-input input');
            if (inp && inp.offsetParent !== null) {
                e.preventDefault();
                inp.focus();
                inp.select();
            } else {
                var mobileSearchBtn = document.querySelector('.header-mobile-search-btn');
                if (mobileSearchBtn && mobileSearchBtn.offsetParent !== null) {
                    e.preventDefault();
                    mobileSearchBtn.click();
                }
            }
            return;
        }
        if (e.key === 'Escape') {
            _hideFlyout(true);
            var drawerEl = _getDrawer();
            var drawerIsOpen = Boolean(drawerEl && (drawerEl.classList.contains('open') || drawerEl.classList.contains('is-drawer-open')));
            // 若顶层存在活动模态弹窗且抽屉未打开，交由 Quasar 弹窗自身处理 ESC 避免穿透干扰
            if (drawerIsOpen || !_hasOpenDialog()) {
                window.sidebarCtrl.closeDrawer();
            }
            var active = document.activeElement;
            if (active && active.closest && active.closest('.header-search-input')) {
                active.blur();
            }
            _syncVisualViewport();
        }
    });

    // ── 绑定遮罩层点击关闭（幂等，复用 ui_helpers 渲染的真实遮罩层） ──
    function _bindDrawerOverlay() {
        var overlay = _getOverlay();
        if (!overlay) {
            overlay = document.createElement('div');
            overlay.id = 'drawerOverlay';
            overlay.className = 'drawer-overlay';
            overlay.setAttribute('aria-hidden', 'true');
            document.body.appendChild(overlay);
        }
        if (!overlay.__drawerClickBound) {
            overlay.__drawerClickBound = true;
            overlay.addEventListener('click', function() {
                window.sidebarCtrl.closeDrawer();
            });
        }
    }

    // ── DOMContentLoaded 初始化 ──
    document.addEventListener('DOMContentLoaded', function() {
        _syncViewportClasses();
        _bindDrawerOverlay();

        // 初始化 Sidebar v3 与移动端底栏高亮（兼容 NiceGUI Vue 异步挂载）
        var _initRetries = 0;
        // 轮询等待 NiceGUI 异步渲染出侧边栏菜单项后完成壳层首屏初始化
        function bootSidebar() {
            _bindDrawerOverlay();
            var sb = _getSidebar();
            var hasItems = sb && sb.querySelector('.sidebar-menu-item');
            if (!sb || !hasItems) {
                if (_initRetries++ < 35) setTimeout(bootSidebar, 110);
                return;
            }
            _initSidebar(false);
            _syncResponsiveLayout(false);
        }
        bootSidebar();

        // 初始化首条 History 状态快照，保证回退至首页时 popstate 仍携带结构化路由对象
        var _initRoute = _parseLocationRoute();
        _syncRouterUrl(_initRoute.page, _initRoute.subtab, true);

        // 幂等绑定窗口加载、历史回放、屏幕旋转、尺寸变化与软键盘视口监听（防止 SPA 重复注册）
        if (!window.__nivoViewportEventsBound) {
            window.__nivoViewportEventsBound = true;
            _lastViewportWidth = window.innerWidth || (document.documentElement && document.documentElement.clientWidth) || 0;
            window.addEventListener('popstate', function(e) {
                var st = (e && e.state && e.state.page) ? e.state : _parseLocationRoute();
                var targetPage = String(st.page || 'dashboard');
                var targetSubtab = String(st.subtab || '');
                _hideFlyout(true);
                window.sidebarCtrl.closeDrawer({ fromNav: true });
                _syncVisualViewport();
                if (typeof window.emitEvent === 'function') {
                    window.emitEvent('nivo-popstate', { page: targetPage, subtab: targetSubtab });
                }
            });
            window.addEventListener('load', function() {
                _bindDrawerOverlay();
                _initSidebar(false);
                _syncResponsiveLayout(false);
                _syncVisualViewport();
            });
            window.addEventListener('orientationchange', function() {
                _syncResponsiveLayout(true);
                _syncVisualViewport();
                // 兼容 iOS Safari 旋转瞬间 innerWidth 延迟 1–2 帧更新的特性，180ms 后二次校准
                if (_orientSettleTimer) clearTimeout(_orientSettleTimer);
                _orientSettleTimer = setTimeout(function() {
                    _orientSettleTimer = null;
                    _lastViewportWidth = window.innerWidth || (document.documentElement && document.documentElement.clientWidth) || 0;
                    _syncResponsiveLayout(true);
                    _syncVisualViewport();
                }, 180);
            });
            window.addEventListener('resize', function() {
                _hideFlyout(false);
                _syncVisualViewport();
                var curW = window.innerWidth || (document.documentElement && document.documentElement.clientWidth) || 0;
                // iOS 软键盘仅触发视口高度变化（宽度未变且输入框聚焦）时跳过整页重排，避免输入闪烁
                if (curW === _lastViewportWidth && _isTextInputFocused()) {
                    return;
                }
                _lastViewportWidth = curW;
                if (_resizeTimer) clearTimeout(_resizeTimer);
                _resizeTimer = setTimeout(function() {
                    _resizeTimer = null;
                    _syncResponsiveLayout(false);
                }, 95);
            });
            if (window.visualViewport && typeof window.visualViewport.addEventListener === 'function') {
                window.visualViewport.addEventListener('resize', _syncVisualViewport);
            }
            document.addEventListener('focusin', function(e) {
                _syncVisualViewport();
                _scrollFocusedInputIntoView(e && e.target);
            });
            document.addEventListener('focusout', function() {
                setTimeout(_syncVisualViewport, 60);
            });
        }
    });
})();
