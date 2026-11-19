'use client';

import { memo, useCallback, useState, type FormEvent } from 'react';
import { useDispatch, useSelector } from 'react-redux';
import type { AppDispatch, RootState } from '@/store';
import { loginThunk, registerThunk } from '@/store/slices/authSlice';
import { showToast } from '@/store/slices/uiSlice';
import { getApiBase, setApiBase } from '@/lib/api';

type AuthTab = 'login' | 'register';

/** 表单字段 */
const PLACEHOLDERS = {
  username: '请输入用户名',
  email: '电子邮箱',
  password: '请输入密码',
};

/**
 * 登录 / 注册弹窗（护照风格 + 邮戳 VISA 装饰）
 * - Tab 切换：注册显示邮箱输入框，登录隐藏
 * - API 地址配置折叠面板，默认 http://localhost:8000
 * - 表单提交加载状态（旋转图标 + 按钮禁用），请求成功/失败 Toast 提示
 */
function AuthOverlay() {
  const dispatch = useDispatch<AppDispatch>();
  // 已登录（有 token 且有用户信息）则隐藏弹窗
  const visible = useSelector((state: RootState) => !(state.auth.token && state.auth.user));
  const submitting = useSelector((state: RootState) => state.auth.submitting);

  const [tab, setTab] = useState<AuthTab>('login');
  const [username, setUsername] = useState('');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [apiBase, setApiBaseInput] = useState<string>(() => getApiBase());

  /** 切换登录/注册 Tab */
  const handleSwitchTab = useCallback((next: AuthTab) => {
    setTab(next);
  }, []);

  /** 表单提交：登录或注册 */
  const handleSubmit = useCallback(
    async (e: FormEvent<HTMLFormElement>) => {
      e.preventDefault();
      if (!username.trim() || !password) return;

      // 折叠面板输入值作为本次请求的基础地址
      setApiBase(apiBase.trim() || getApiBase());

      try {
        if (tab === 'register') {
          await dispatch(registerThunk({ username: username.trim(), email, password })).unwrap();
          dispatch(showToast({ message: '欢迎加入途灵 RouteMind！' }));
        } else {
          await dispatch(loginThunk({ username: username.trim(), password })).unwrap();
          dispatch(showToast({ message: '欢迎回来！' }));
        }
        // 成功后重置表单
        setPassword('');
      } catch (err) {
        // RTK 的 unwrap() 抛出的是 miniSerializeError 生成的普通对象（不是 Error 实例），
        // 用 instanceof 判类型会全部落空、真实文案被吞成兜底文案，故直接按字段取；
        // msg 是后端统一错误体 {code,msg,data} 的字段，缺它就会重新掉回"操作失败"
        const message =
          (err as { detail?: string })?.detail ||
          (err as { msg?: string })?.msg ||
          (err as { message?: string })?.message ||
          '操作失败';
        dispatch(showToast({ message, type: 'error' }));
      }
    },
    [apiBase, dispatch, email, password, tab, username],
  );

  return (
    <main className={`auth-overlay ${visible ? '' : 'hidden'}`} role="dialog" aria-modal="true" aria-label="途灵账号入口">
      <section className="auth-shell hero" data-enter aria-labelledby="auth-title">
        <div className="auth-story">
          <div className="auth-brand">
            <span className="auth-brand__mark"><i className="fa-solid fa-route" /></span>
            <span>途灵</span>
          </div>
          <div className="auth-story__copy">
            <p className="auth-kicker">你的旅行工作台</p>
            <h1 id="auth-title">AI 旅行，<br />清晰成行。</h1>
            <p>一次填写出发地、日期和偏好，接着完成交通、住宿与逐日规划。</p>
          </div>
          <ol className="auth-steps" aria-label="规划流程">
            <li><span>01</span><strong>填写需求</strong></li>
            <li><span>02</span><strong>并行查询</strong></li>
            <li><span>03</span><strong>生成行程</strong></li>
          </ol>
        </div>

        <div className="auth-panel">
          <div className="auth-panel__heading">
            <p className="auth-kicker">{tab === 'login' ? '欢迎回来' : '开始使用'}</p>
            <h2>{tab === 'login' ? '登录途灵' : '创建途灵账号'}</h2>
          </div>

          <div className="auth-tabs" role="tablist" aria-label="账号操作">
          {(['login', 'register'] as const).map((key) => (
            <button
              key={key}
              type="button"
              onClick={() => handleSwitchTab(key)}
              role="tab"
              aria-selected={tab === key}
              className={tab === key ? 'is-active' : ''}
            >
              {key === 'login' ? '登录' : '注册'}
            </button>
          ))}
          </div>

          <form onSubmit={handleSubmit} className="auth-form">
            <label>
              <span>用户名</span>
            <input
              type="text"
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              placeholder={PLACEHOLDERS.username}
              autoComplete="username"
              required
            />
            </label>

            {tab === 'register' && (
              <label>
                <span>电子邮箱</span>
              <input
                type="email"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder={PLACEHOLDERS.email}
                autoComplete="email"
                required={tab === 'register'}
              />
              </label>
            )}

            <label>
              <span>密码</span>
            <input
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder={PLACEHOLDERS.password}
              autoComplete={tab === 'login' ? 'current-password' : 'new-password'}
              required
            />
            </label>

            <button type="submit" disabled={submitting} className="auth-submit">
              {submitting ? <><i className="fa-solid fa-spinner fa-spin" /> 验证中…</> : tab === 'register' ? '创建账号' : '进入工作台'}
            </button>
          </form>

          <details className="auth-settings">
            <summary>连接设置</summary>
            <p>填写后端服务地址。本地运行通常无需修改。</p>
            <label>
              <span>后端地址</span>
              <input
                type="url"
                value={apiBase}
                onChange={(e) => setApiBaseInput(e.target.value)}
                onBlur={() => setApiBase(apiBase.trim() || getApiBase())}
              />
            </label>
          </details>
        </div>
      </section>
    </main>
  );
}

export default memo(AuthOverlay);
