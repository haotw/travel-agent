'use client';

import { memo } from 'react';

/**
 * 软件界面的静态背景层。动效只留给按钮、卡片和新消息，
 * 避免持续飞行动画干扰阅读。
 */
function DecorBackground() {
  return (
    <div aria-hidden className="app-background" />
  );
}

export default memo(DecorBackground);
