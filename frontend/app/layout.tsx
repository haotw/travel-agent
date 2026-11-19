import type { Metadata, Viewport } from 'next';
import type { ReactNode } from 'react';
import './globals.css';
import Providers from './providers';

export const metadata: Metadata = {
  title: '途灵 RouteMind：AI 旅行规划应用',
  description: '填写出发地、日期和偏好，在一次对话中完成交通、住宿与逐日行程规划。',
  openGraph: {
    title: '途灵 RouteMind：AI 旅行规划应用',
    description: '在一次对话中完成交通、住宿与逐日行程规划。',
    type: 'website',
  },
};

export const viewport: Viewport = {
  width: 'device-width',
  initialScale: 1,
};

/**
 * 根布局：
 * - Google Fonts 外链（Outfit / DM Mono）
 * - Font Awesome 6.4.0 CDN 外链（不做本地打包）
 * - 全局 Redux Provider（自定义持久化层在 store 创建时同步 rehydrate）
 */
export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html
      lang="zh-CN"
      className="m-enter"
      data-type="software"
      data-radius="soft"
      data-buttons="tonal"
      data-ground="sage"
    >
      <head>
        <meta name="page-type" content="software" />
        <meta name="site-kind" content="software" />
        <meta name="theme-color" content="#161c1a" />
        <link rel="preconnect" href="https://fonts.googleapis.com" />
        <link rel="preconnect" href="https://fonts.gstatic.com" crossOrigin="anonymous" />
        <link
          href="https://fonts.googleapis.com/css2?family=DM+Mono:wght@400;500&family=Outfit:wght@400;500;600&display=swap"
          rel="stylesheet"
        />
        <link
          rel="stylesheet"
          href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.4.0/css/all.min.css"
        />
      </head>
      <body>
        <Providers>{children}</Providers>
      </body>
    </html>
  );
}
