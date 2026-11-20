'use client';

import { memo, useState } from 'react';
import { useDispatch } from 'react-redux';
import type { AppDispatch } from '@/store';
import { sendMessageThunk } from '@/store/slices/chatSlice';
import CityPicker from './CityPicker'; // [MERGE] 全国城市选择器（出发地单选/目的地多选）
import type { TripFormPayload } from '@/lib/types';

/** [MERGE] 旅行需求表单：新建会话时结构化收集需求，提交后走既有 SSE 链路 */

/** 交通方式多选项（多选 = 后端并行查询后对比） */
const TRANSPORT_OPTIONS = [
  { value: '航班', icon: 'fa-plane' },
  { value: '高铁', icon: 'fa-train' },
  { value: '自驾', icon: 'fa-car' },
] as const;

/** 旅行偏好多选项 */
const PREFERENCE_OPTIONS = [
  { value: '美食探店', icon: 'fa-utensils' },
  { value: '文化探索', icon: 'fa-landmark' },
  { value: '历史古迹', icon: 'fa-gopuram' },
  { value: '休闲度假', icon: 'fa-umbrella-beach' },
  { value: '户外冒险', icon: 'fa-mountain-sun' },
  { value: '城市漫步', icon: 'fa-city' },
] as const;

/** 预算档位单选（不再提供「不限」：必须选择具体金额档位） */
const BUDGET_OPTIONS = ['3000 以内', '3000-8000', '8000-15000', '15000 以上'] as const;

/** 酒店档位单选 */
const HOTEL_OPTIONS = ['不限', '经济型', '舒适型', '高端豪华', '民宿特色'] as const;

/** [MERGE] 餐饮类型多选项（对齐后端 food_planning 三类，表单直传免对话确认） */
const FOOD_OPTIONS = [
  { value: '特色美食', icon: 'fa-plate-wheat' },
  { value: '连锁快餐', icon: 'fa-burger' },
  { value: '本地小吃', icon: 'fa-bowl-food' },
] as const;

/**
 * [FORM] 表单选项 → 后端枚举（后端 app/schemas/message.py 的 TripForm）。
 * 按钮上的中文照旧拼进 content 给模型读；这里换成代码认的值，随 form 一起传，后端直接用。
 */
type Transport = TripFormPayload['transport_types'][number];
type Style = TripFormPayload['travel_styles'][number];
type Food = TripFormPayload['food_preferences'][number];
const TRANSPORT_CODE: Record<string, Transport> = { 航班: 'flight', 高铁: 'train', 自驾: 'driving' };
// 后端旅行风格只有 4 种：历史古迹并入文化，城市漫步并入休闲（中文原样在 content 里，模型写行程时能看到）
const PREFERENCE_CODE: Record<string, Style> = {
  美食探店: 'food', 文化探索: 'culture', 历史古迹: 'culture',
  休闲度假: 'relaxation', 户外冒险: 'adventure', 城市漫步: 'relaxation',
};
const FOOD_CODE: Record<string, Food> = { 特色美食: 'specialty', 连锁快餐: 'chain', 本地小吃: 'local' };
const HOTEL_CODE: Record<string, TripFormPayload['accommodation_types']> = {
  不限: [], 经济型: ['economy_hotel'], 舒适型: ['comfort_hotel'], 高端豪华: ['star_hotel'], 民宿特色: ['hostel'],
};
// 每人预算档位 → [下限, 上限]；「15000 以上」没有上限，传 0
const BUDGET_RANGE: Record<string, [number, number]> = {
  '3000 以内': [0, 3000], '3000-8000': [3000, 8000], '8000-15000': [8000, 15000], '15000 以上': [15000, 0],
};

/** [FORM] 把选中的中文选项换成后端枚举（去重，保持勾选顺序；表里没有的丢掉） */
function codes<T>(labels: string[], table: Record<string, T>): T[] {
  const out: T[] = [];
  for (const label of labels) {
    const code = table[label];
    if (code !== undefined && !out.includes(code)) out.push(code);
  }
  return out;
}

/** 表单状态类型 */
interface TripFormState {
  origin: string;
  destination: string[]; // [MERGE] 目的地改为多选（全国城市选择器）
  date: string;
  days: string;
  adults: string;
  children: string;
  budget: string;
  transports: string[];
  preferences: string[];
  hotel: string;
  foods: string[]; // [MERGE] 餐饮偏好多选
}

/** 输入框通用样式（与全站 primary 色系一致） */
const inputCls =
  'trip-input';

/** 多选 chip 通用切换 */
function toggle(list: string[], v: string): string[] {
  return list.includes(v) ? list.filter((x) => x !== v) : [...list, v];
}

/** 今日日期（本地时区 YYYY-MM-DD）：作为出发日期下限，禁用所有已过期日期 */
function todayStr(): string {
  const d = new Date();
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

function TripForm() {
  const dispatch = useDispatch<AppDispatch>();
  // [TEST] 联调默认值：出发地/目的地/预算/偏好预填，测试时只需补日期即可提交
  // （目的地 2 城 → 天数下限 = 2×2 = 4 天，故 days 默认 4，否则会被必填校验拦下）
  const [form, setForm] = useState<TripFormState>({
    origin: '北京',
    destination: ['上海', '天津'], // [MERGE] 多选：留空由 AI 推荐目的地
    date: '',
    days: '4',
    adults: '2',
    children: '0',
    budget: '3000-8000',
    transports: ['高铁'],
    preferences: ['美食探店', '文化探索'],
    hotel: '不限',
    foods: ['特色美食', '连锁快餐', '本地小吃'], // [MERGE] 餐饮偏好默认全选
  });
  const [error, setError] = useState('');
  // [MERGE] AI 全程自动确认：勾选后交通/酒店/餐饮由 AI 直接选定，免逐项等待
  // [TEST] 联调默认关闭：走卡片流程（高铁/酒店卡片下发前端选择），需自动确认时手动勾选
  const [autoConfirm, setAutoConfirm] = useState(false);
  // 多目的地可选：用户逐站指定行程天数；关闭时后端继续使用原来的平均分配
  const [customizeCityStays, setCustomizeCityStays] = useState(false);
  const [cityStayDays, setCityStayDays] = useState<Record<string, string>>({});
  // 后端会把“同时也是出发地”的目的地放到路线最前面，这里使用同样顺序提交，避免字段顺序不一致
  const stayCities = form.origin && form.destination.includes(form.origin)
    ? [form.origin, ...form.destination.filter((city) => city !== form.origin)]
    : form.destination;
  const travelDaysForValidation = Math.max(1, parseInt(form.days, 10) || 1);
  const assignedStayDays = stayCities.reduce(
    (sum, city) => sum + (parseInt(cityStayDays[city], 10) || 0),
    0,
  );
  const missingStayCities = stayCities.filter((city) => !cityStayDays[city]?.trim());
  const invalidStayCities = stayCities.filter(
    (city) => cityStayDays[city]?.trim() && (parseInt(cityStayDays[city], 10) || 0) < 1,
  );
  const cityStayValidationError = customizeCityStays && stayCities.length > 1
    ? missingStayCities.length
      ? `请填写${missingStayCities.join('、')}的停留天数`
      : invalidStayCities.length
        ? `${invalidStayCities.join('、')}至少安排 1 天`
        : assignedStayDays > travelDaysForValidation
          ? `已分配 ${assignedStayDays} 天，超过旅行天数 ${assignedStayDays - travelDaysForValidation} 天`
          : assignedStayDays < travelDaysForValidation
            ? `已分配 ${assignedStayDays} 天，还差 ${travelDaysForValidation - assignedStayDays} 天`
            : ''
    : '';

  /** 必填校验 + 序列化为需求文本（给模型读、存进聊天记录）+ [FORM] 结构化字段（给后端直接用），走既有 sendMessageThunk */
  const handleSubmit = () => {
    // [MERGE] 目的地改为可选：未填时引导后端按预算/交通/偏好推荐旅游目的地
    if (!form.origin.trim() || !form.date) {
      setError('请填写出发地与日期');
      return;
    }
    // 过期日期硬校验：原生 min 可被手输/脚本绕过，提交前拦截早于今天的日期
    if (form.date < todayStr()) {
      setError('出发日期不能早于今天，请重新选择');
      return;
    }
    setError('');
    const adults = Math.max(1, parseInt(form.adults) || 1);
    const children = Math.max(0, parseInt(form.children) || 0);
    const days = Math.max(1, parseInt(form.days) || 1);
    // [MERGE] 多目的地天数校验（与后端报告层硬拦同源）：下限 = 目的地数 × 2
    const neededDays = form.destination.length * 2;
    if (form.destination.length > 1 && days < neededDays) {
      setError(
        `您选择了 ${form.destination.length} 个目的地，至少需要 ${neededDays} 天（目的地数 × 2），请调整天数或减少目的地`,
      );
      return;
    }
    let cityStays: TripFormPayload['city_stays'] = [];
    if (customizeCityStays && form.destination.length > 1) {
      if (cityStayValidationError) {
        setError(cityStayValidationError);
        return;
      }
      cityStays = stayCities.map((city) => ({
        city,
        days: Math.max(0, parseInt(cityStayDays[city], 10) || 0),
      }));
    }
    // [MERGE] 目的地多选：顿号拼接（与后端 _split_cities 分隔符对齐）
    const destText = form.destination.join('、');
    const head = destText
      ? `我想去${destText}旅行，请帮我规划行程。`
      : '我还不知道去哪里旅行，请根据我的预算、交通方式和旅行偏好，推荐适合旅游的目的地（每个候选地请附上当地旅游特色介绍，如代表景点、景观亮点与玩法），再帮我规划行程。';
    const lines = [
      head,
      `- 出发地：${form.origin.trim()}`,
      `- 出发日期：${form.date}`,
      `- 旅行天数：${days} 天`,
      `- 出行人数：成人 ${adults} 人${children > 0 ? ` + 儿童 ${children} 人（12 岁以下）` : ''}`,
    ];
    lines.push(`- 预算：每人 ${form.budget} 元`);
    if (form.transports.length)
      lines.push(`- 交通方式：${form.transports.join('、')}（请并行查询这些方式的班次与价格并对比）`);
    if (form.preferences.length) lines.push(`- 旅行偏好：${form.preferences.join('、')}`);
    if (form.hotel !== '不限') lines.push(`- 酒店偏好：${form.hotel}`);
    // [MERGE] 餐饮偏好直传：后端 food_planning 快速通道识别后免反问直接推进
    if (form.foods.length) lines.push(`- 餐饮偏好：${form.foods.join('、')}`);
    if (cityStays.length) lines.push(`- 每站天数：${cityStays.map((stay) => `${stay.city}${stay.days}天`).join('、')}`);
    // [MERGE] AI 全程自动确认：交通/酒店/餐饮由 AI 按最优规则直接选定并推进
    if (autoConfirm) lines.push('- 确认方式：全程交给 AI 自动确认（请直接按最优选择推进，无需逐步询问我）');
    // [FORM] 同一份表单再按后端枚举传一份结构化字段：后端直接用这些值，不再让模型从上面的文字里读
    const [budgetMin, budgetMax] = BUDGET_RANGE[form.budget] ?? [0, 0];
    const payload: TripFormPayload = {
      departure_city: form.origin.trim(),
      departure_date: form.date,
      travel_days: days,
      destination: destText,
      adult_count: adults,
      children_count: children,
      budget_min: budgetMin,
      budget_max: budgetMax,
      transport_types: codes(form.transports, TRANSPORT_CODE),
      travel_styles: codes(form.preferences, PREFERENCE_CODE),
      food_preferences: codes(form.foods, FOOD_CODE),
      accommodation_types: HOTEL_CODE[form.hotel] ?? [],
      special_needs: '',
      auto_confirm: autoConfirm,
      city_stays: cityStays,
    };
    dispatch(sendMessageThunk({ content: lines.join('\n'), form: payload }));
  };

  return (
    <form
      className="trip-form"
      onSubmit={(e) => {
        e.preventDefault();
        handleSubmit();
      }}
    >
      {/* 标题区 */}
      <div className="trip-form__header">
        <div className="trip-form__icon">
          <i className="fa-solid fa-paper-plane" />
        </div>
        <div>
          <h1 className="trip-form__title">规划一趟旅行</h1>
          <p className="trip-form__lead">填写出发地、日期和偏好，交通与酒店会并行查询。</p>
        </div>
      </div>

      {/* 基础信息：两列栅格 */}
      <div className="trip-form__grid">
        <label className="block">
          <span className="mb-1 block text-xs font-semibold text-text-serif">
            出发地 <i className="fa-solid fa-star-of-life text-[8px] text-red-400" />
          </span>
          {/* [MERGE] 出发地：全国城市单选（可搜索模糊匹配） */}
          <CityPicker
            multiple={false}
            placeholder="点击选择城市"
            className={inputCls}
            value={form.origin ? [form.origin] : []}
            onChange={(v) => setForm({ ...form, origin: v[0] ?? '' })}
          />
        </label>
        <label className="block">
          <span className="mb-1 block text-xs font-semibold text-text-serif">
            目的地
            <span className="ml-1 font-normal text-text-light">（可多选，留空由 AI 推荐）</span>
          </span>
          {/* [MERGE] 目的地：全国城市多选（可搜索模糊匹配，多目的地由后端分段规划） */}
          <CityPicker
            multiple
            placeholder="点击选择城市，可多选"
            className={inputCls}
            value={form.destination}
            onChange={(v) => {
              setForm({ ...form, destination: v });
              setCityStayDays((current) => Object.fromEntries(v.map((city) => [city, current[city] ?? ''])));
              if (v.length < 2) setCustomizeCityStays(false);
              setError('');
            }}
          />
        </label>
        <label className="block">
          <span className="mb-1 block text-xs font-semibold text-text-serif">
            出发日期 <i className="fa-solid fa-star-of-life text-[8px] text-red-400" />
          </span>
          <div className="relative">
            <input
              type="date"
              lang="zh-CN"
              aria-label="出发日期，年/月/日"
              min={todayStr()}
              className={`${inputCls} ${form.date ? '' : 'trip-date-empty'}`}
              value={form.date}
              onChange={(e) => setForm({ ...form, date: e.target.value })}
            />
            {!form.date && (
              <span className="trip-date-placeholder pointer-events-none absolute inset-y-0 left-3 flex items-center text-sm text-text-light">
                年/月/日
              </span>
            )}
          </div>
        </label>
        <label className="block">
          <span className="mb-1 block text-xs font-semibold text-text-serif">
            旅行天数 <i className="fa-solid fa-star-of-life text-[8px] text-red-400" />
          </span>
          <input
            type="number"
            min={1}
            max={30}
            className={inputCls}
            value={form.days}
              onChange={(e) => {
                setForm({ ...form, days: e.target.value });
                setError('');
              }}
          />
        </label>
        <label className="block">
          <span className="mb-1 block text-xs font-semibold text-text-serif">
            成人 <i className="fa-solid fa-star-of-life text-[8px] text-red-400" />
          </span>
          <input
            type="number"
            min={1}
            max={20}
            className={inputCls}
            value={form.adults}
            onChange={(e) => setForm({ ...form, adults: e.target.value })}
          />
        </label>
        <label className="block">
          <span className="mb-1 block text-xs font-semibold text-text-serif">
            儿童
            <span className="ml-1 font-normal text-text-light">（12 岁以下）</span>
          </span>
          <input
            type="number"
            min={0}
            max={10}
            className={inputCls}
            value={form.children}
            onChange={(e) => setForm({ ...form, children: e.target.value })}
          />
        </label>
      </div>

      {/* 多目的地时可选填；不启用就沿用后端的平均分配 */}
      {form.destination.length > 1 && (
        <div className={`mt-3 rounded-lg border border-dashed p-3 transition ${
          cityStayValidationError
            ? 'border-red-400 bg-red-50/70 ring-1 ring-red-200'
            : 'border-primary/30 bg-primary/5'
        }`}>
          <label className="flex cursor-pointer items-center gap-2">
            <input
              type="checkbox"
              checked={customizeCityStays}
              onChange={(e) => {
                setCustomizeCityStays(e.target.checked);
                setError('');
              }}
              className="h-4 w-4 accent-[var(--color-primary,#0d9488)]"
            />
            <span className="text-xs font-semibold text-text-serif">自定义每站天数</span>
            <span className="text-xs font-normal text-text-light">不填写则平均分配</span>
          </label>
          {customizeCityStays && (
            <div className="trip-stay-grid mt-2 grid grid-cols-2 gap-2">
              {stayCities.map((city) => (
                <label key={city} className="block">
                  <span className="mb-1 block text-xs text-text-serif">{city}</span>
                  <div className="flex items-center gap-1.5">
                    <input
                      type="number"
                      min={1}
                      max={30}
                      placeholder="天数"
                      className={`${inputCls} ${cityStayValidationError ? 'border-red-400 ring-2 ring-red-200' : ''}`}
                      value={cityStayDays[city] ?? ''}
                      aria-invalid={Boolean(cityStayValidationError)}
                      aria-describedby="city-stays-status"
                      onChange={(e) => {
                        setCityStayDays({ ...cityStayDays, [city]: e.target.value });
                        setError('');
                      }}
                    />
                    <span className="shrink-0 text-xs text-text-light">天</span>
                  </div>
                </label>
              ))}
              <p
                id="city-stays-status"
                role={cityStayValidationError ? 'alert' : undefined}
                className={`col-span-2 text-xs font-medium ${
                  cityStayValidationError ? 'text-red-600' : 'text-emerald-600'
                }`}
              >
                <i className={`fa-solid ${cityStayValidationError ? 'fa-circle-exclamation' : 'fa-circle-check'} mr-1`} />
                {cityStayValidationError || `分配正确：已分配 ${assignedStayDays} 天，旅行共 ${travelDaysForValidation} 天`}
              </p>
            </div>
          )}
        </div>
      )}

      {/* 每人预算单选 chips（对齐后端 budget_min/budget_max 元/人 语义） */}
      <div className="mt-3">
        <span className="mb-1.5 block text-xs font-semibold text-text-serif">
          每人预算
          <span className="ml-1 font-normal text-text-light">（元/人）</span>
        </span>
        <div className="flex flex-wrap gap-2">
          {BUDGET_OPTIONS.map((b) => (
            <button
              key={b}
              type="button"
              onClick={() => setForm({ ...form, budget: b })}
              className={`rounded-full border px-3 py-1 text-xs transition ${
                form.budget === b
                  ? 'border-primary bg-primary text-white shadow-icon'
                  : 'border-black/10 bg-white/70 text-text-light hover:border-primary/50'
              }`}
            >
              {b}
            </button>
          ))}
        </div>
      </div>

      {/* 交通方式多选 chips（多选 = 并行查询对比） */}
      <div className="mt-3">
        <span className="mb-1.5 block text-xs font-semibold text-text-serif">
          交通方式
          <span className="ml-1 font-normal text-text-light">可多选，将并行查询后对比</span>
        </span>
        <div className="flex flex-wrap gap-2">
          {TRANSPORT_OPTIONS.map((t) => (
            <button
              key={t.value}
              type="button"
              onClick={() => setForm({ ...form, transports: toggle(form.transports, t.value) })}
              className={`rounded-full border px-3 py-1 text-xs transition ${
                form.transports.includes(t.value)
                  ? 'border-primary bg-primary text-white shadow-icon'
                  : 'border-black/10 bg-white/70 text-text-light hover:border-primary/50'
              }`}
            >
              <i className={`fa-solid ${t.icon} mr-1`} /> {t.value}
            </button>
          ))}
        </div>
      </div>

      {/* 旅行偏好多选 chips */}
      <div className="mt-3">
        <span className="mb-1.5 block text-xs font-semibold text-text-serif">
          旅行偏好
          <span className="ml-1 font-normal text-text-light">可多选</span>
        </span>
        <div className="flex flex-wrap gap-2">
          {PREFERENCE_OPTIONS.map((p) => (
            <button
              key={p.value}
              type="button"
              onClick={() => setForm({ ...form, preferences: toggle(form.preferences, p.value) })}
              className={`rounded-full border px-3 py-1 text-xs transition ${
                form.preferences.includes(p.value)
                  ? 'border-accent bg-accent text-white shadow-icon'
                  : 'border-black/10 bg-white/70 text-text-light hover:border-accent/50'
              }`}
            >
              <i className={`fa-solid ${p.icon} mr-1`} /> {p.value}
            </button>
          ))}
        </div>
      </div>

      {/* 酒店档位单选 chips */}
      <div className="mt-3">
        <span className="mb-1.5 block text-xs font-semibold text-text-serif">酒店偏好</span>
        <div className="flex flex-wrap gap-2">
          {HOTEL_OPTIONS.map((h) => (
            <button
              key={h}
              type="button"
              onClick={() => setForm({ ...form, hotel: h })}
              className={`rounded-full border px-3 py-1 text-xs transition ${
                form.hotel === h
                  ? 'border-primary bg-primary text-white shadow-icon'
                  : 'border-black/10 bg-white/70 text-text-light hover:border-primary/50'
              }`}
            >
              {h}
            </button>
          ))}
        </div>
      </div>

      {/* [MERGE] 餐饮类型多选 chips（表单直传，省一轮对话确认） */}
      <div className="mt-3">
        <span className="mb-1.5 block text-xs font-semibold text-text-serif">
          餐饮偏好
          <span className="ml-1 font-normal text-text-light">可多选，选后免对话确认</span>
        </span>
        <div className="flex flex-wrap gap-2">
          {FOOD_OPTIONS.map((f) => (
            <button
              key={f.value}
              type="button"
              onClick={() => setForm({ ...form, foods: toggle(form.foods, f.value) })}
              className={`rounded-full border px-3 py-1 text-xs transition ${
                form.foods.includes(f.value)
                  ? 'border-primary bg-primary text-white shadow-icon'
                  : 'border-black/10 bg-white/70 text-text-light hover:border-primary/50'
              }`}
            >
              <i className={`fa-solid ${f.icon} mr-1`} /> {f.value}
            </button>
          ))}
        </div>
      </div>

      {/* [MERGE] AI 全程自动确认开关：勾选后交通/酒店/餐饮由 AI 直接选定推进 */}
      <label className="mt-4 flex cursor-pointer items-center gap-2 rounded-lg border border-dashed border-primary/40 bg-primary/5 px-3 py-2">
        <input
          type="checkbox"
          checked={autoConfirm}
          onChange={(e) => setAutoConfirm(e.target.checked)}
          className="h-4 w-4 accent-[var(--color-primary,#0d9488)]"
        />
        <span className="text-xs text-text-serif">
          全程交给 AI 自动确认
          <span className="ml-1 font-normal text-text-light">（AI 按最优性价比直接选定交通/酒店/餐饮，最快出行程）</span>
        </span>
      </label>

      {/* 提交区 */}
      {error && <p className="mt-3 text-xs text-red-500">{error}</p>}
      <button
        type="submit"
        disabled={Boolean(cityStayValidationError)}
        className="trip-form__submit"
      >
        <i className="fa-solid fa-wand-magic-sparkles mr-1.5" /> 开始规划
      </button>
    </form>
  );
}

export default memo(TripForm);
