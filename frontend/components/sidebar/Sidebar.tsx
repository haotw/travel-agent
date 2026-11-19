'use client';

import { memo, useCallback, useEffect, useRef, useState } from 'react';
import { FixedSizeList, type ListChildComponentProps } from 'react-window';
import { useDispatch, useSelector } from 'react-redux';
import type { AppDispatch, RootState } from '@/store';
import {
  createConversationThunk,
  switchConversationThunk,
} from '@/store/slices/chatSlice';
import { logoutThunk } from '@/store/slices/authSlice';
import { showToast } from '@/store/slices/uiSlice';
import type { Conversation } from '@/lib/types';
import ConversationItem from './ConversationItem';

/** 虚拟滚动行高度：原卡片 padding(14×2) + 标题 20 + 间距 4 + 时间 16 + 行间留白 ≈ 76 */
const ROW_HEIGHT = 76;

/** 虚拟列表行数据 */
interface RowData {
  conversations: Conversation[];
  activeId: string | null;
  onSelect: (id: string) => void;
}

/** 虚拟列表行：只渲染可视区域内的对话，大量对话不卡顿 */
function ConversationRow({ index, style, data }: ListChildComponentProps<RowData>) {
  const conv = data.conversations[index];
  return (
    <div style={style} className="px-1">
      <ConversationItem
        conversation={conv}
        active={conv.id === data.activeId}
        onSelect={data.onSelect}
      />
    </div>
  );
}

/**
 * 左侧护照风格侧边栏
 * - 品牌 logo、用户头像（用户名首字母）、用户名展示
 * - 新建行程按钮、历史对话列表（react-window 虚拟滚动）
 * - 登出按钮：清空 redux 状态 + 弹出登录弹窗
 * - 900px 以下：横向收起，仅保留新建对话图标按钮
 */
function Sidebar() {
  const dispatch = useDispatch<AppDispatch>();
  const user = useSelector((state: RootState) => state.auth.user);
  const conversations = useSelector((state: RootState) => state.chat.conversations);
  const currentConversationId = useSelector(
    (state: RootState) => state.chat.currentConversationId,
  );

  // —— 虚拟列表容器高度测量（ResizeObserver，窗口 resize 节流感知） ——
  const listAreaRef = useRef<HTMLDivElement>(null);
  const [listHeight, setListHeight] = useState(0);
  const [mobileOpen, setMobileOpen] = useState(false);

  useEffect(() => {
    const el = listAreaRef.current;
    if (!el) return;
    const update = () => setListHeight(el.clientHeight);
    update();
    const observer = new ResizeObserver(update);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  const handleSelect = useCallback(
    (id: string) => {
      dispatch(switchConversationThunk(id));
      setMobileOpen(false);
    },
    [dispatch],
  );

  const handleNewChat = useCallback(() => {
    dispatch(createConversationThunk());
    setMobileOpen(false);
  }, [dispatch]);

  const handleLogout = useCallback(() => {
    dispatch(logoutThunk());
    dispatch(showToast({ message: '已退出旅程' }));
    setMobileOpen(false);
  }, [dispatch]);

  // [MERGE] 挂载标记：user 来自客户端持久化恢复，SSR 阶段恒为默认值——
  // 直接渲染会导致头像文本 SSR("U")/客户端(真实首字母)不一致触发 Hydration Error
  const [mounted, setMounted] = useState(false);
  useEffect(() => setMounted(true), []);

  // 用户名首字母（对应原 updateUserInfo 逻辑）
  const avatarText = mounted ? (user?.username || user?.email || 'U')[0].toUpperCase() : 'U';

  const rowData: RowData = {
    conversations,
    activeId: currentConversationId,
    onSelect: handleSelect,
  };

  const drawer = (
    <div className="sidebar-drawer">
      <div className="sidebar-head">
        <div className="sidebar-brand">
          <span><i className="fa-solid fa-route" /></span>
          <strong>途灵</strong>
        </div>
        <button className="sidebar-close" type="button" onClick={() => setMobileOpen(false)} aria-label="关闭会话列表">
          <i className="fa-solid fa-xmark" />
        </button>
        <div className="sidebar-user">
          <div className="sidebar-avatar">{avatarText}</div>
          <div>
            <h4>{mounted ? user?.username || '旅行者' : '旅行者'}</h4>
            <span>当前账号</span>
          </div>
        </div>
      </div>

      <button onClick={handleNewChat} className="sidebar-new" type="button">
        <i className="fa-solid fa-plus" />
        <span>规划新行程</span>
      </button>

      <div className="sidebar-history">
        <div className="sidebar-label">最近行程</div>
        <div ref={listAreaRef} className="min-h-0 flex-1">
          {/* [MERGE] mounted 前强制渲染空态（与 SSR 一致）：conversations 来自客户端恢复、
              listHeight 来自客户端测量，SSR 均无法预知，直接渲染会触发 Hydration Error */}
          {!mounted || conversations.length === 0 ? (
            <div className="sidebar-empty">暂无行程记录</div>
          ) : (
            <FixedSizeList
              height={listHeight}
              width="100%"
              itemCount={conversations.length}
              itemSize={ROW_HEIGHT}
              itemData={rowData}
            >
              {ConversationRow}
            </FixedSizeList>
          )}
        </div>
      </div>

      <button onClick={handleLogout} className="sidebar-logout" type="button">
        <i className="fa-solid fa-arrow-right-from-bracket" /> 退出登录
      </button>
    </div>
  );

  return (
    <>
      <div className="sidebar-mobile-bar">
        <div className="sidebar-brand"><span><i className="fa-solid fa-route" /></span><strong>途灵</strong></div>
        <div>
          <button type="button" onClick={handleNewChat} aria-label="规划新行程"><i className="fa-solid fa-plus" /></button>
          <button type="button" onClick={() => setMobileOpen(true)} aria-label="打开会话列表" aria-expanded={mobileOpen}><i className="fa-solid fa-bars" /></button>
        </div>
      </div>
      <aside className={`app-sidebar ${mobileOpen ? 'is-open' : ''}`}>
        {drawer}
      </aside>
      {mobileOpen && <button className="sidebar-backdrop" type="button" onClick={() => setMobileOpen(false)} aria-label="关闭会话列表" />}
    </>
  );
}

export default memo(Sidebar);
