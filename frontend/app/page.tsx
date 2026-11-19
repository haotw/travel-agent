'use client';

import { memo, useEffect, useState } from 'react';
import dynamic from 'next/dynamic';
import { useDispatch, useSelector } from 'react-redux';
import type { AppDispatch, RootState } from '@/store';
import { fetchConversationsThunk } from '@/store/slices/chatSlice';
import DecorBackground from '../components/common/DecorBackground';
import Sidebar from '../components/sidebar/Sidebar';
import ChatMain from '../components/chat/ChatMain';

// 性能优化：非首屏次要组件懒加载（next/dynamic + ssr:false），
// 拆分 chunk，减少首屏初始 JS 体积。
const Toast = dynamic(() => import('../components/common/Toast'), { ssr: false });
const AuthOverlay = dynamic(() => import('../components/auth/AuthOverlay'), {
  ssr: false,
});
const PlanModal = dynamic(() => import('../components/chat/PlanModal'), { ssr: false });

/**
 * 首页根入口：承载全局装饰层、主布局、登录弹窗与 Toast
 */
function HomePage() {
  const dispatch = useDispatch<AppDispatch>();
  const token = useSelector((state: RootState) => state.auth.token);
  const user = useSelector((state: RootState) => state.auth.user);
  // 服务端无法读取 localStorage。等客户端挂载后再按持久化登录态切换界面，
  // 保证服务端首屏和客户端第一次渲染一致，避免 Hydration mismatch。
  const [mounted, setMounted] = useState(false);
  const authenticated = mounted && Boolean(token && user);

  useEffect(() => setMounted(true), []);

  useEffect(() => {
    // 对应原 DOMContentLoaded 逻辑：已登录则拉取对话列表
    if (token && user) {
      dispatch(fetchConversationsThunk());
    }
  }, [token, user, dispatch]);

  return (
    <>
      {authenticated && (
        <>
          {/* 全局静态背景 */}
          <DecorBackground />

          {/* 主布局：桌面侧栏 + 移动端抽屉 + 聊天工作区 */}
          <div className="app-shell">
            <Sidebar />
            <ChatMain />
          </div>
          <PlanModal />
        </>
      )}

      <AuthOverlay />
      <Toast />
    </>
  );
}

export default memo(HomePage);
