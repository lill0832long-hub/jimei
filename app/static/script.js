/**
 * AI 财务系统 V5.1 — 前端交互引擎（瑞士私行 · 旗舰侧边栏 v3 版）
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
 * - 可选 /swarm-visual 深色工蜂布局体检 HUD（Ctrl+Shift+D）
 * - 手机端底部导航栏与抽屉式侧边栏
 */

(function() {
    var REDUCED_MOTION = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    // ── Sidebar v3 常量与持久化键 ──
    var LS_COLLAPSED  = 'nivo_sidebar_collapsed';
    var LS_WIDTH      = 'nivo_sidebar_width';
    var LS_OPEN_GROUP = 'nivo_sidebar_open_group';
    var LS_ORDER      = 'nivo_sidebar_order_v1';

    var DEFAULT_WIDTH   = 224;
    var MIN_WIDTH       = 180;
    var MAX_WIDTH       = 340;
    var COLLAPSED_WIDTH = 64;

    var _lastCapsuleTop = null;
    var _stretchTimer = null;
    var _settleTimer = null;
    var _savedWidth = DEFAULT_WIDTH;
    var _isResizing = false;
    var _dragState = null;
    var _lastDragEndAt = 0;
    var _defaultOrder = null;

    // 悬浮二级菜单 & 折叠态工具提示状态
    var _flyoutEl = null;
    var _flyoutHideTimer = null;
    var _flyoutGroupKey = null;
    var _tooltipEl = null;

    function _lsGet(key) {
        try { return localStorage.getItem(key); } catch (e) { return null; }
    }
    function _lsSet(key, val) {
        try { localStorage.setItem(key, val); } catch (e) {}
    }
    function _lsRemove(key) {
        try { localStorage.removeItem(key); } catch (e) {}
    }

    function _getSidebar() {
        return document.querySelector('.sidebar-nav');
    }

    function _getScrollBody(sidebar) {
        if (!sidebar) return null;
        return sidebar.querySelector('#sidebarScrollBody') || sidebar;
    }

    // ── 1. 滑动式选中指示器 ──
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

    function _updateActiveGroupMarkers(sidebar, activeEl) {
        if (!sidebar) return;
        var activeBlock = activeEl ? activeEl.closest('.sidebar-group-block') : null;
        sidebar.querySelectorAll('.sidebar-group-block').forEach(function(block) {
            block.classList.toggle('has-active-child', block === activeBlock);
        });
    }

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

    function _syncSidebarCapsule(animate) {
        var sidebar = _getSidebar();
        if (!sidebar) return;
        var scrollBody = _getScrollBody(sidebar);
        if (!scrollBody) return;

        var activeEl = scrollBody.querySelector('.sidebar-menu-item.sidebar-menu-active');
        _updateActiveGroupMarkers(sidebar, activeEl);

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

    function _scheduleCapsuleSettle(delayMs, animate) {
        if (_settleTimer) clearTimeout(_settleTimer);
        _settleTimer = setTimeout(function() {
            _settleTimer = null;
            _syncSidebarCapsule(Boolean(animate));
        }, delayMs || 300);
    }

    // ── 2. 悬浮式二级导航面板 & 折叠态工具提示 ──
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
            var itemBtn = e.target.closest('.sidebar-flyout-item');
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

    function _ensureTooltip() {
        if (_tooltipEl && document.body.contains(_tooltipEl)) return _tooltipEl;
        _tooltipEl = document.createElement('div');
        _tooltipEl.id = 'sidebarUtilityTooltip';
        _tooltipEl.className = 'sidebar-utility-tooltip';
        _tooltipEl.setAttribute('role', 'tooltip');
        document.body.appendChild(_tooltipEl);
        return _tooltipEl;
    }

    function _showTooltip(anchorEl, text) {
        if (!anchorEl || !text) return;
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

    function _hideTooltip() {
        if (_tooltipEl) _tooltipEl.classList.remove('is-open');
    }

    function _cancelFlyoutHide() {
        if (_flyoutHideTimer) {
            clearTimeout(_flyoutHideTimer);
            _flyoutHideTimer = null;
        }
    }

    function _scheduleFlyoutHide(delay) {
        _cancelFlyoutHide();
        _flyoutHideTimer = setTimeout(function() {
            _hideFlyout(true);
        }, delay == null ? 180 : delay);
    }

    function _hideFlyout(immediate) {
        _cancelFlyoutHide();
        if (_flyoutEl) {
            _flyoutEl.classList.remove('is-open');
        }
        _flyoutGroupKey = null;
        document.querySelectorAll('.sidebar-group-block.is-flyout-open').forEach(function(b) {
            b.classList.remove('is-flyout-open');
        });
        if (immediate) _hideTooltip();
    }

    function _openFlyoutForHeader(headerEl) {
        if (!headerEl || _dragState || _isResizing) return;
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

        var gkey = block.getAttribute('data-group') || '';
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
        _flyoutGroupKey = gkey;

        // 定位并防止超出视口底部
        var sbRect = sidebar.getBoundingClientRect();
        var hdrRect = headerEl.getBoundingClientRect();
        var popH = pop.offsetHeight || (48 + itemButtons.length * 36);
        var topPos = Math.max(66, Math.min(window.innerHeight - popH - 12, hdrRect.top - 6));

        pop.style.left = Math.round(sbRect.right + 10) + 'px';
        pop.style.top = Math.round(topPos) + 'px';
        pop.classList.add('is-open');
    }

    // ── 3. 平滑折叠侧边栏 ──
    function _applyWidth(sidebar, px, animate) {
        if (!sidebar) return;
        var prevTrans = sidebar.style.transition;
        if (!animate) sidebar.style.transition = 'none';
        sidebar.style.width = px + 'px';
        sidebar.style.minWidth = px + 'px';
        if (!animate) {
            sidebar.offsetWidth; // force reflow
            sidebar.style.transition = prevTrans || '';
        }
    }

    function _setCollapsed(collapsed, animate) {
        var sidebar = _getSidebar();
        if (!sidebar) return;
        _hideFlyout(true);

        var isCol = Boolean(collapsed);
        sidebar.classList.toggle('sidebar-collapsed', isCol);
        _applyWidth(sidebar, isCol ? COLLAPSED_WIDTH : _savedWidth, animate);

        var btn = sidebar.querySelector('#sidebarCollapseBtn');
        if (btn) {
            btn.setAttribute('aria-label', isCol ? '展开侧边栏' : '收起侧边栏');
            btn.setAttribute('title', isCol ? '展开侧边栏' : '收起侧边栏');
            var lbl = btn.querySelector('.sidebar-collapse-label');
            if (lbl) lbl.textContent = isCol ? '展开菜单' : '收起菜单';
        }

        _lsSet(LS_COLLAPSED, isCol ? '1' : '0');
        _syncSidebarCapsule(Boolean(animate));
        if (animate) _scheduleCapsuleSettle(335, false);
    }

    // ── 4. 手风琴式子菜单 ──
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

    function _toggleGroup(gkey) {
        var sidebar = _getSidebar();
        if (!sidebar || !gkey) return;
        var block = sidebar.querySelector('.sidebar-group-block[data-group="' + gkey + '"]');
        if (!block) return;
        var wasOpen = block.classList.contains('is-expanded');
        _hideFlyout(true);
        _setOpenGroup(wasOpen ? null : gkey, true, true);
    }

    // ── 5. 可调整宽度的侧边栏 ──
    function _bindResizeHandle(sidebar) {
        var handle = sidebar.querySelector('#sidebarResizeHandle');
        if (!handle || handle.__resizeBound) return;
        handle.__resizeBound = true;

        var badge = sidebar.querySelector('#sidebarWidthBadge');
        var startX = 0;
        var startW = DEFAULT_WIDTH;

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

    function _ordersEqual(a, b) {
        if (!a || !b) return true;
        return JSON.stringify(a) === JSON.stringify(b);
    }

    function _updateCustomOrderFlag(sidebar) {
        if (!sidebar || !_defaultOrder) return;
        var current = _readCurrentOrder(sidebar);
        sidebar.classList.toggle('has-custom-order', !_ordersEqual(current, _defaultOrder));
    }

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

    function _saveOrder(sidebar) {
        var order = _readCurrentOrder(sidebar);
        if (_defaultOrder && _ordersEqual(order, _defaultOrder)) {
            _lsRemove(LS_ORDER);
        } else {
            _lsSet(LS_ORDER, JSON.stringify(order));
        }
        _updateCustomOrderFlag(sidebar);
    }

    function _clearDragIndicators(sidebar) {
        if (!sidebar) return;
        sidebar.querySelectorAll('.drag-over-before, .drag-over-after, .is-dragging').forEach(function(el) {
            el.classList.remove('drag-over-before', 'drag-over-after', 'is-dragging');
        });
    }

    function _bindDragAndDrop(sidebar) {
        if (sidebar.__dndBound) return;
        sidebar.__dndBound = true;

        var currentDropTarget = null;
        var dropBefore = true;

        sidebar.addEventListener('dragstart', function(e) {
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

        // 3. 恢复折叠态（首屏无动画瞬时落位）
        var savedCollapsed = _lsGet(LS_COLLAPSED) === '1';
        _setCollapsed(savedCollapsed, false);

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

        // 5. 绑定事件（幂等防重复）
        if (!sidebar.__v3Bound) {
            sidebar.__v3Bound = true;

            // 点击手风琴分组头 / 折叠按钮 / 重置排序按钮
            sidebar.addEventListener('click', function(e) {
                if (Date.now() - _lastDragEndAt < 180) {
                    e.preventDefault();
                    e.stopPropagation();
                    return;
                }
                var collapseBtn = e.target.closest('#sidebarCollapseBtn');
                if (collapseBtn) {
                    e.preventDefault();
                    window.sidebarCtrl.toggleCollapse();
                    return;
                }
                var resetBtn = e.target.closest('#sidebarResetOrderBtn');
                if (resetBtn) {
                    e.preventDefault();
                    window.sidebarCtrl.resetOrder();
                    return;
                }
                var hdr = e.target.closest('.sidebar-group-header');
                if (hdr) {
                    e.preventDefault();
                    if (sidebar.classList.contains('sidebar-collapsed')) {
                        _openFlyoutForHeader(hdr);
                    } else {
                        _toggleGroup(hdr.getAttribute('data-group'));
                    }
                }
            });

            // 键盘可访问性（Enter/Space 切换手风琴）
            sidebar.addEventListener('keydown', function(e) {
                if (e.key !== 'Enter' && e.key !== ' ') return;
                var hdr = e.target.closest('.sidebar-group-header');
                if (!hdr) return;
                e.preventDefault();
                if (sidebar.classList.contains('sidebar-collapsed')) {
                    _openFlyoutForHeader(hdr);
                } else {
                    _toggleGroup(hdr.getAttribute('data-group'));
                }
            });

            // 悬浮二级导航（折叠态全部主菜单 + 展开态已收起分组）与折叠态工具提示
            sidebar.addEventListener('mouseover', function(e) {
                var hdr = e.target.closest('.sidebar-group-header');
                if (hdr && sidebar.contains(hdr)) {
                    _openFlyoutForHeader(hdr);
                    return;
                }
                if (sidebar.classList.contains('sidebar-collapsed')) {
                    var utilBtn = e.target.closest('.sidebar-utility-item');
                    if (utilBtn) {
                        _hideFlyout(false);
                        _showTooltip(utilBtn, utilBtn.getAttribute('data-label'));
                        return;
                    }
                    var colBtn = e.target.closest('#sidebarCollapseBtn');
                    if (colBtn) {
                        _hideFlyout(false);
                        _showTooltip(colBtn, '展开菜单');
                        return;
                    }
                }
            });

            sidebar.addEventListener('mouseout', function(e) {
                var fromHdr = e.target.closest('.sidebar-group-header');
                if (fromHdr) {
                    var toEl = e.relatedTarget;
                    if (!toEl || (!fromHdr.contains(toEl) && !(_flyoutEl && _flyoutEl.contains(toEl)))) {
                        _scheduleFlyoutHide(180);
                    }
                }
                var fromUtil = e.target.closest('.sidebar-utility-item, #sidebarCollapseBtn');
                if (fromUtil && (!e.relatedTarget || !fromUtil.contains(e.relatedTarget))) {
                    _hideTooltip();
                }
            });

            // 滚动主体滚动时隐藏悬浮面板，避免漂浮错位
            scrollBody.addEventListener('scroll', function() {
                if (_flyoutEl && _flyoutEl.classList.contains('is-open')) {
                    _hideFlyout(false);
                }
            }, { passive: true });

            // 监听手风琴展开/收起过渡结束，精准校准胶囊位置
            sidebar.addEventListener('transitionend', function(e) {
                if (e.propertyName === 'grid-template-rows' || e.propertyName === 'width') {
                    _syncSidebarCapsule(false);
                }
            });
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
        if (sidebar && sidebar.contains(e.target) && e.target.closest('.sidebar-group-header')) return;
        _hideFlyout(false);
    }, { passive: true });

    // ── 对外暴露 Sidebar 控制器 ──
    window.sidebarCtrl = {
        init: function(force) {
            return _initSidebar(Boolean(force));
        },
        setActiveItem: function(pageKey) {
            if (!pageKey) return;
            var sidebar = _getSidebar();
            document.querySelectorAll('.sidebar-menu-item').forEach(function(el) {
                el.classList.remove('sidebar-menu-active');
            });
            var activeEl = sidebar ? sidebar.querySelector('.sidebar-menu-item[data-page="' + pageKey + '"]') : null;
            if (activeEl) {
                activeEl.classList.add('sidebar-menu-active');
                // 展开态下若目标页面所属分组正收起，自动平滑展开该手风琴分组
                var ownerBlock = activeEl.closest('.sidebar-group-block');
                if (sidebar && ownerBlock && !sidebar.classList.contains('sidebar-collapsed') && !ownerBlock.classList.contains('is-expanded')) {
                    _setOpenGroup(ownerBlock.getAttribute('data-group'), true, true);
                    return;
                }
            }
            _syncSidebarCapsule(true);
        },
        syncCapsule: function(animate) {
            _syncSidebarCapsule(Boolean(animate));
        },
        toggleGroup: function(gkey) {
            _toggleGroup(gkey);
        },
        openGroup: function(gkey) {
            _setOpenGroup(gkey, true, true);
        },
        toggleCollapse: function() {
            var sidebar = _getSidebar();
            if (!sidebar) return;
            _setCollapsed(!sidebar.classList.contains('sidebar-collapsed'), true);
        },
        setWidth: function(px) {
            var sidebar = _getSidebar();
            if (!sidebar) return;
            var clamped = Math.max(MIN_WIDTH, Math.min(MAX_WIDTH, Math.round(Number(px) || DEFAULT_WIDTH)));
            _savedWidth = clamped;
            _lsSet(LS_WIDTH, String(clamped));
            if (!sidebar.classList.contains('sidebar-collapsed')) {
                _applyWidth(sidebar, clamped, true);
                _scheduleCapsuleSettle(335, false);
            }
        },
        resetOrder: function() {
            var sidebar = _getSidebar();
            if (!sidebar || !_defaultOrder) return;
            _applyOrder(sidebar, _defaultOrder);
            _lsRemove(LS_ORDER);
            _updateCustomOrderFlag(sidebar);
            _syncSidebarCapsule(true);
        },
        getOrder: function() {
            return _readCurrentOrder(_getSidebar());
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

    // ── 凭证录入表格全局交互引擎（置于全局 script.js，杜绝 SPA 切页后 v5collectEntries 未定义） ──
    function _getActiveVcTable() {
        var dlgTable = document.querySelector('.q-dialog #vcTable');
        if (dlgTable && dlgTable.offsetParent !== null) return dlgTable;
        var tables = document.querySelectorAll('#vcTable');
        for (var i = tables.length - 1; i >= 0; i--) {
            if (tables[i].offsetParent !== null) return tables[i];
        }
        return tables[0] || null;
    }

    function _escHtmlAttr(str) {
        return String(str == null ? '' : str)
            .replace(/&/g, '&amp;')
            .replace(/"/g, '&quot;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;');
    }

    window.v5init = true;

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

    window.v5delRow = function(btn) {
        var row = btn && btn.closest ? btn.closest('tr') : null;
        var tbody = row ? row.closest('tbody') : null;
        var table = row ? row.closest('table') : null;
        if (tbody && tbody.querySelectorAll('tr').length > 2) {
            row.remove();
            window.v5calcTotals(table);
        }
    };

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

    // ── 暗色主题 ──
    window.toggleDarkTheme = function() {
        var isDark = document.body.getAttribute('data-theme') !== 'dark';
        document.body.setAttribute('data-theme', isDark ? 'dark' : 'light');
        _lsSet('theme', isDark ? 'dark' : 'light');
    };

    // ── 手机端导航函数 ──
    window.navigateTo = function(page) {
        document.querySelectorAll('.bottom-nav-item').forEach(function(el) {
            el.classList.toggle('active', el.dataset.page === page);
        });
        window.sidebarCtrl.closeDrawer();
        window.location.href = '/?page=' + page;
    };

    // ── KPI 卡片克制光标光斑 + 边框提亮 + ≤2.2° 轻微 3D 倾斜 ──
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
            var nx = ((x / rect.width) - 0.5) * 2;
            var ny = ((y / rect.height) - 0.5) * 2;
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

    // ── Ctrl+K / ⌘K 聚焦快捷搜索 + Ctrl+Shift+D 切换 Swarm HUD + Esc 关闭浮层 ──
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
            _hideFlyout(true);
            var active = document.activeElement;
            if (active && active.closest && active.closest('.header-search-input')) {
                active.blur();
            } else if (window.swarmHud && window.swarmHud.isOpen()) {
                window.swarmHud.close();
            }
        }
    });

    // ── 可选 /swarm-visual 深色工蜂布局体检 HUD ──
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
        // 1. 初始化手机端底部导航栏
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

        // 2. 初始化手机端抽屉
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

        // 3. 同步 sidebar 菜单到手机抽屉 + 初始化 Sidebar v3（兼容 NiceGUI Vue 异步挂载）
        var _initRetries = 0;
        function bootSidebar() {
            var sb = _getSidebar();
            var hasItems = sb && sb.querySelector('.sidebar-menu-item');
            if (!sb || !hasItems) {
                if (_initRetries++ < 30) setTimeout(bootSidebar, 110);
                return;
            }
            _initSidebar(false);

            var drawerMenu = document.getElementById('drawerMenuContent');
            if (drawerMenu && drawerMenu.children.length === 0) {
                sb.querySelectorAll('.sidebar-group-header, .sidebar-menu-item').forEach(function(item) {
                    var clone = item.cloneNode(true);
                    clone.style.display = '';
                    clone.style.width = '100%';
                    drawerMenu.appendChild(clone);
                });
                drawerMenu.addEventListener('click', function(e) {
                    var btn = e.target.closest('.sidebar-menu-item');
                    if (!btn) return;
                    var page = btn.dataset.page;
                    if (!page) return;
                    window.sidebarCtrl.closeDrawer();
                    window.location.href = '/?page=' + page;
                });
            }
        }
        bootSidebar();

        window.addEventListener('load', function() {
            _initSidebar(false);
            _syncSidebarCapsule(false);
        });
        window.addEventListener('resize', function() {
            _hideFlyout(false);
            _syncSidebarCapsule(false);
            if (window.swarmHud && window.swarmHud.isOpen()) window.swarmHud.rescan();
        });

        // 4. 恢复主题
        if (_lsGet('theme') === 'dark') {
            document.body.setAttribute('data-theme', 'dark');
        }
    });
})();
