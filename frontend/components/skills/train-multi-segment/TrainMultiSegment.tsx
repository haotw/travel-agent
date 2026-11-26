'use client';

/**
 * 多段高铁行程 UI Skill（skill_name = train_multi_segment）
 *
 * 交互规则（严格遵守；段数**动态**，示例为「石家庄→北京→上海→石家庄」3 段闭环）：
 *   1. 后端一次性【并行】拉取全部段班次，前端不做查询。
 *   2. 组件按 payload.segments.length = N 自动生成子步骤（**禁止硬编码段数**）：
 *        第 1 步  选第 1 段车次 → 选中后【下一步】点亮
 *        ……
 *        第 N 步  选第 N 段车次 → 【下一步】文案变【预览全部行程】
 *        第 N+1 步 预览汇总 → 仅此页提供【提交确认】
 *   3. 支持【上一步】回退修改前面已选中的车次。
 *   4. 取消逐段单独确认，只在预览页做一次全局提交。
 *   5. 各段都需要选择车次。空候选段可以调整条件后重新查询。
 *   6. **不做任何列车时间冲突校验**：不比对到站/发车先后，界面也不出现冲突提示。
 *   7. 提交时发送各段选择和候选版本，收到版本冲突时只要求重选过期段。
 */

import { memo, useCallback, useMemo, useState } from 'react';
import {
  TRAIN_MULTI_SEGMENT_SKILL,
  type SkillSubmitResult,
  type TrainMultiSegmentSkillData,
  type TrainMultiSegmentSubmitPayload,
  type TrainOption,
  type TrainSegment,
  type StationOption,
  type TrainSearchCriteria,
  type TrainRequeryResult,
  type TrainSelectionMap,
  type TrainStage,
} from './types';

export interface TrainMultiSegmentProps {
  /** 后端 Skill 出参（并行查询后的结构化数据） */
  data: TrainMultiSegmentSkillData;
  /** 全局提交回调：仅在预览页点击【提交确认】时触发一次 */
  onSubmit: (payload: TrainMultiSegmentSubmitPayload) => Promise<SkillSubmitResult | undefined> | void;
  /** 提交中标记（由上层控制，用于置灰提交按钮） */
  submitting?: boolean;
  /** [MERGE] 已提交标记：卡片提交成功后仍保留在对话流中展示，此时锁定交互（上一步/提交均禁用） */
  submitted?: boolean;
  /** [MERGE] 已提交前的选中账本（切回会话时复原预览） */
  initialSelections?: Record<string, string>;
  /** 只重新查询当前段，不推进状态机。 */
  onRequery?: (segmentId: string, candidateVersion: number, criteria: TrainSearchCriteria) => Promise<TrainRequeryResult>;
}

// ==================== 取数工具 ====================

/** 按 option_id（身份）在段内取趟次；车次号可重复，不能用 trainNo 查 */
function findTrain(segment: TrainSegment, optionId?: string): TrainOption | undefined {
  if (!optionId) return undefined;
  return segment.train_list.find((item) => item.option_id === optionId);
}

/** 12306 官方名称通常不带“站”；仅补展示后缀，查询和提交始终使用 station.code。 */
function stationLabel(name: string): string {
  const normalized = name.trim();
  return normalized.endsWith('站') ? normalized : normalized + '站';
}

const INVALID_STATION_NAMES = new Set(['type', 'text', 'id', 'content', 'role', 'mimetype', 'mime_type']);

/** 历史卡片可能保存过 MCP 协议字段；任何脏选项都不能进入下拉框。 */
function realStationOptions(options?: StationOption[]): StationOption[] {
  return (options ?? []).filter((station) => {
    const name = station.name.trim().toLowerCase();
    return Boolean(name) &&
      !INVALID_STATION_NAMES.has(name) &&
      /^[A-Z0-9]{2,10}$/i.test(station.code.trim());
  });
}

// ==================== 子组件：进度条 ====================

/** 进度条节点：按 segments 动态生成 N 个段节点 + 1 个预览节点（总步数 = N+1） */
function SkillProgress({
  segments,
  activeIndex,
}: {
  segments: TrainSegment[];
  /** 当前激活节点下标；段选择阶段为段下标，预览阶段为 segments.length */
  activeIndex: number;
}) {
  const nodes = useMemo(
    () => [
      ...segments.map((segment, index) => {
        // 空段（本次实时无候选）标记为可跳过：指示器按"已完成"呈现，不滞留成待办
        const skippable = false;
        return {
          key: segment.segment_id,
          label: `第 ${index + 1} 段`,
          sub: skippable
            ? `${segment.from}→${segment.to} · 可跳过`
            : `${segment.from}→${segment.to}`,
          skippable,
        };
      }),
      { key: 'preview', label: '预览确认', sub: '提交前最终核对', skippable: false },
    ],
    [segments],
  );

  return (
    <ol className="mb-5 flex items-center gap-1">
      {nodes.map((node, index) => {
        // 可跳过段一律按"已完成/可跳过"呈现，不再滞留为待办；预览节点不参与跳过判定
        const done = index < activeIndex || node.skippable;
        const active = index === activeIndex && !node.skippable;
        return (
          <li key={node.key} className="flex min-w-0 flex-1 items-center gap-1">
            <div className="flex min-w-0 flex-col items-center gap-1">
              <span
                className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-full border text-xs font-semibold transition-colors ${
                  node.skippable
                    ? 'border-amber-300 bg-amber-50 text-amber-600'
                    : done
                      ? 'border-primary bg-primary text-white'
                      : active
                        ? 'border-accent bg-accent/15 text-accent'
                        : 'border-black/10 bg-white/70 text-text-light'
                }`}
              >
                {node.skippable ? (
                  <i className="fa-solid fa-forward-step" />
                ) : done ? (
                  <i className="fa-solid fa-check" />
                ) : (
                  index + 1
                )}
              </span>
              <span
                className={`truncate text-[11px] ${
                  node.skippable
                    ? 'text-amber-600'
                    : active
                      ? 'font-semibold text-accent'
                      : 'text-text-light'
                }`}
              >
                {node.label}
              </span>
              <span className="truncate text-[10px] text-text-light/80">{node.sub}</span>
            </div>
            {index < nodes.length - 1 && (
              <span
                className={`mb-7 h-px flex-1 ${done ? 'bg-primary/40' : 'bg-black/10'}`}
              />
            )}
          </li>
        );
      })}
    </ol>
  );
}

// ==================== 子组件：车次卡片 ====================

/** 余票状态配色：无票/候补走红黄，有票走主色 */
function ticketStatusClass(status: string): string {
  if (status.includes('无票')) return 'bg-red-50 text-red-500 border-red-200';
  if (status.includes('候补')) return 'bg-amber-50 text-amber-600 border-amber-200';
  return 'bg-primary/10 text-primary border-primary/20';
}

interface TrainCardProps {
  train: TrainOption;
  /** 是否已选中（选中高亮） */
  selected: boolean;
  onPick: (optionId: string) => void;
}

function TrainCard({ train, selected, onPick }: TrainCardProps) {
  // [MERGE] 选中身份用 option_id：车次号在同段可重复（如两趟 G1308），用 trainNo 会同时勾选
  return (
    <button
      type="button"
      onClick={() => onPick(train.option_id)}
      aria-pressed={selected}
      className={`w-full rounded-md border p-4 text-left transition-all duration-200 ${
        selected
          ? 'border-primary bg-primary/5 shadow-icon'
          : 'border-black/10 bg-white/70 hover:border-primary/50 hover:bg-white'
      }`}
    >
      {/* 第一行：车次号 + 余票状态 */}
      <div className="mb-2 flex items-center justify-between gap-2">
        <span className="font-serif text-lg font-bold text-text-serif">
          {train.trainNo}
          {selected && <i className="fa-solid fa-circle-check ml-2 text-sm text-primary" />}
        </span>
        <span className={`rounded-full border px-2 py-0.5 text-[11px] ${ticketStatusClass(train.ticketStatus)}`}>
          {train.ticketStatus}
        </span>
      </div>

      {/* 第二行：站点与时刻 */}
      <div className="flex items-center gap-3 text-sm text-text-main">
        <span className="shrink-0 text-right">
          <span className="block font-semibold">{train.startTime}</span>
          <span className="block text-[11px] text-text-light">{train.startStation}</span>
        </span>
        <span className="flex min-w-0 flex-1 flex-col items-center">
          <span className="text-[11px] text-text-light">{train.duration}</span>
          <span className="flex w-full items-center gap-1 text-text-light/60">
            <span className="h-px flex-1 bg-current" />
            <i className="fa-solid fa-train-subway text-[10px]" />
            <span className="h-px flex-1 bg-current" />
          </span>
        </span>
        <span className="shrink-0">
          <span className="block font-semibold">{train.endTime}</span>
          <span className="block text-[11px] text-text-light">{train.endStation}</span>
        </span>
      </div>

      {/* 第三行：座位与票价 */}
      <div className="mt-2 flex items-center justify-between text-xs text-text-light">
        <span>{train.seatType}</span>
        <span className="font-semibold text-accent">¥{train.price}</span>
      </div>
    </button>
  );
}

// ==================== 主组件 ====================

function TrainMultiSegment({
  data,
  onSubmit,
  submitting = false,
  submitted = false,
  initialSelections,
  onRequery,
}: TrainMultiSegmentProps) {
  const [segments, setSegments] = useState(data.segments);

  /** 状态机当前阶段（交互规则的唯一流向控制；段数由 segments.length 决定） */
  const [stage, setStage] = useState<TrainStage>('select');
  /** 当前段下标 0 … N-1（预览阶段保持在末段，便于【上一步】回到末段改选） */
  const [stepIndex, setStepIndex] = useState(0);
  /** 选择账本：segment_id → option_id */
  const [selections, setSelections] = useState<TrainSelectionMap>(initialSelections ?? {});
  const [filtersOpen, setFiltersOpen] = useState<Record<string, boolean>>({});
  const [criteriaDrafts, setCriteriaDrafts] = useState<Record<string, TrainSearchCriteria>>(() =>
    Object.fromEntries(data.segments.map((segment) => [segment.segment_id, segment.criteria ?? {
      from_station_code: null, to_station_code: null, departure_time_start: null,
      departure_time_end: null, seat_type: '二等座',
    }])),
  );
  const [requerying, setRequerying] = useState(false);
  const [filterError, setFilterError] = useState('');

  const isPreview = submitted || stage === 'preview';
  const isLastStep = stepIndex >= segments.length - 1;
  const currentSegment = segments[stepIndex];
  const currentSelection = currentSegment
    ? selections[currentSegment.segment_id]
    : undefined;
  /** 空候选不再跳过：用户需调整条件、重试或更换交通方式。 */
  const currentEmpty = Boolean(currentSegment) && currentSegment.train_list.length === 0;

  /** 所有行程段都选定车次后才能提交。 */
  const allSelected = segments.every(
    (segment) =>
      Boolean(selections[segment.segment_id]),
  );
  const canSubmit = allSelected && !requerying && !submitting && !submitted;

  /** 选中车次：只写账本（值为 option_id，阶段恒为 select，无需额外状态跃迁） */
  const handlePick = useCallback((segmentId: string, optionId: string) => {
    setSelections((prev) => ({ ...prev, [segmentId]: optionId }));
  }, []);

  const updateCriteria = useCallback((segmentId: string, patch: Partial<TrainSearchCriteria>) => {
    setCriteriaDrafts((prev) => ({ ...prev, [segmentId]: { ...prev[segmentId], ...patch } }));
    setFilterError('');
  }, []);

  const handleRequery = useCallback(async (restore = false) => {
    if (!currentSegment || !onRequery || requerying) return;
    const criteria: TrainSearchCriteria = restore
      ? { from_station_code: null, to_station_code: null, departure_time_start: null,
          departure_time_end: null, seat_type: '二等座' }
      : criteriaDrafts[currentSegment.segment_id];
    if (criteria.departure_time_start && criteria.departure_time_end &&
        criteria.departure_time_start >= criteria.departure_time_end) {
      setFilterError('结束时间必须晚于开始时间');
      return;
    }
    setRequerying(true);
    try {
      const result = await onRequery(currentSegment.segment_id, currentSegment.candidate_version ?? 1, criteria);
      if (result.segment && ['OK', 'NO_MATCH', 'NO_AVAILABLE_TICKET', 'STALE_CANDIDATE'].includes(result.code)) {
        setSegments((prev) => prev.map((segment) =>
          segment.segment_id === result.segment?.segment_id ? result.segment! : segment));
        setCriteriaDrafts((prev) => ({ ...prev, [currentSegment.segment_id]: result.segment!.criteria ?? criteria }));
        setSelections((prev) => {
          const next = { ...prev };
          delete next[currentSegment.segment_id];
          return next;
        });
        setFilterError(result.code === 'OK' ? '' : result.msg);
      } else {
        setFilterError(result.msg);
      }
    } catch (error) {
      setFilterError(error instanceof Error ? error.message : '重新查询失败，请稍后重试');
    } finally {
      setRequerying(false);
    }
  }, [criteriaDrafts, currentSegment, onRequery, requerying]);

  const handleToggleFilters = useCallback(() => {
    if (!currentSegment) return;
    const segmentId = currentSegment.segment_id;
    const opening = !filtersOpen[segmentId];
    setFiltersOpen((prev) => ({ ...prev, [segmentId]: opening }));
    if (!opening || !onRequery || requerying) return;

    const rawFrom = currentSegment.from_station_options ?? [];
    const rawTo = currentSegment.to_station_options ?? [];
    const dirty = realStationOptions(rawFrom).length !== rawFrom.length ||
      realStationOptions(rawTo).length !== rawTo.length ||
      rawFrom.length === 0 || rawTo.length === 0;
    if (dirty) void handleRequery(true);
  }, [currentSegment, filtersOpen, handleRequery, onRequery, requerying]);

  /** 当前段选好后继续，最后一段之后进入预览。 */
  const handleNext = useCallback(() => {
    if (!currentSelection) return;
    if (isLastStep) {
      setStage('preview');
      return;
    }
    setStepIndex((prev) => Math.min(prev + 1, segments.length - 1));
  }, [currentSelection, isLastStep, segments.length]);

  /** 【上一步】：从预览回到末段改选；段内回退一段（第 1 步时按钮置灰） */
  const handlePrev = useCallback(() => {
    if (isPreview) {
      setStage('select');
      return;
    }
    setStepIndex((prev) => Math.max(0, prev - 1));
  }, [isPreview]);

  /** 提交全部选择。遇到旧候选时只重置过期的段。 */
  const handleSubmit = useCallback(async () => {
    if (!canSubmit) return;
    const result = await onSubmit({
      skill_name: TRAIN_MULTI_SEGMENT_SKILL,
      segments: segments.map((segment) => {
        const picked = findTrain(segment, selections[segment.segment_id]);
        return {
          segment_id: segment.segment_id,
          option_id: selections[segment.segment_id],
          trainNo: picked?.trainNo ?? '',
          candidate_version: segment.candidate_version ?? 1,
        };
      }),
    });
    const updates = new Map(result?.updatedSegments?.map((segment) => [segment.segment_id, segment]));
    const firstUpdated = segments.findIndex((segment) => updates.has(segment.segment_id));
    if (firstUpdated < 0) return;

    setSegments((prev) => prev.map((segment) => updates.get(segment.segment_id) ?? segment));
    setSelections((prev) => {
      const next = { ...prev };
      for (const id of updates.keys()) delete next[id];
      return next;
    });
    setCriteriaDrafts((prev) => {
      const next = { ...prev };
      for (const segment of updates.values()) {
        if (segment.criteria) next[segment.segment_id] = segment.criteria;
      }
      return next;
    });
    setFilterError('');
    setStepIndex(firstUpdated);
    setStage('select');
  }, [canSubmit, onSubmit, segments, selections]);

  /** 预览页合计票价（仅汇总已返回的 price，不做任何重新查询） */
  const pickedTotal = useMemo(
    () =>
      segments.reduce(
        (sum, segment) =>
          sum + (findTrain(segment, selections[segment.segment_id])?.price ?? 0),
        0,
      ),
    [segments, selections],
  );

  return (
    <section className="glass-card w-full rounded-lg bg-white/85 p-6">
      {/* 标题区：Skill 标识 + 并行查询说明 */}
      <header className="mb-4 flex items-start justify-between gap-3">
        <div>
          <h3 className="font-serif text-xl text-text-serif">
            <i className="fa-solid fa-train mr-2 text-accent" />
            多段高铁行程
          </h3>
          <p className="mt-1 text-xs text-text-light">
            共 {segments.length} 段 · 分 {segments.length + 1} 步完成选择 ·
            后端已一次性并行查询全部段班次
          </p>
        </div>
        <span className="shrink-0 rounded-full bg-primary/10 px-3 py-1 text-[11px] text-primary">
          {data.skill_name}
        </span>
      </header>

      {/* 进度条：段选择阶段指向当前段；预览阶段指向预览节点（末位） */}
      <SkillProgress
        segments={segments}
        activeIndex={isPreview ? segments.length : stepIndex}
      />

      {/* 主体一：逐段选择（第 1 ~ N 步，N 由 segments.length 决定） */}
      {!isPreview && (
        <div>
          <div className="mb-3 flex flex-wrap items-center gap-2 text-sm">
            <span className="rounded-full bg-accent/10 px-3 py-0.5 text-xs font-semibold text-accent">
              Step {stepIndex + 1} / {segments.length}
            </span>
            <span className="font-semibold text-text-serif">
              {currentSegment.from} → {currentSegment.to}
            </span>
            <span className="text-xs text-text-light">
              {currentSegment.date}
              {currentSegment.queried_at ? ` · 查询于 ${currentSegment.queried_at}` : ''}
            </span>
          </div>
          <div className="flex flex-col gap-3">
            {currentEmpty ? (
              /* 本次实时无候选（查询超时/失败偶发）：只提示、不阻塞——可直接跳过，费用按估算计入 */
              <p className="rounded-md border border-amber-200 bg-amber-50 px-4 py-3 text-xs text-amber-700">
                {currentSegment.query_message || '该段暂未查询到实时班次，请调整条件或重试。'}
              </p>
            ) : (
              currentSegment.train_list.map((train) => (
                <TrainCard
                  key={train.option_id}
                  train={train}
                  selected={currentSelection === train.option_id}
                  onPick={(optionId) => handlePick(currentSegment.segment_id, optionId)}
                />
              ))
            )}
          </div>
          {onRequery && (
            <div className="mt-4 rounded-md border border-black/10 bg-white/60 p-4">
              <button type="button"
                onClick={handleToggleFilters}
                className="flex w-full items-center justify-between text-sm font-semibold text-text-serif">
                <span>没有合适的车次？调整查询条件</span>
                <i className={`fa-solid fa-chevron-${filtersOpen[currentSegment.segment_id] ? 'up' : 'down'} text-xs`} />
              </button>
              {filtersOpen[currentSegment.segment_id] && (() => {
                const criteria = criteriaDrafts[currentSegment.segment_id];
                return <div className="mt-4 grid gap-3 sm:grid-cols-2">
                  <label className="text-xs text-text-light">出发站
                    <select value={criteria.from_station_code ?? ''}
                      onChange={(event) => updateCriteria(currentSegment.segment_id, { from_station_code: event.target.value || null })}
                      className="mt-1 w-full rounded-sm border border-black/15 bg-white px-3 py-2 text-sm text-text-main">
                      <option value="">系统推荐（{currentSegment.from}）</option>
                      {realStationOptions(currentSegment.from_station_options).map((station) =>
                        <option key={station.code} value={station.code}>{stationLabel(station.name)}</option>)}
                    </select>
                  </label>
                  <label className="text-xs text-text-light">到达站
                    <select value={criteria.to_station_code ?? ''}
                      onChange={(event) => updateCriteria(currentSegment.segment_id, { to_station_code: event.target.value || null })}
                      className="mt-1 w-full rounded-sm border border-black/15 bg-white px-3 py-2 text-sm text-text-main">
                      <option value="">系统推荐（{currentSegment.to}）</option>
                      {realStationOptions(currentSegment.to_station_options).map((station) =>
                        <option key={station.code} value={station.code}>{stationLabel(station.name)}</option>)}
                    </select>
                  </label>
                  <label className="text-xs text-text-light">最早出发
                    <input type="time" value={criteria.departure_time_start ?? ''}
                      onChange={(event) => updateCriteria(currentSegment.segment_id, { departure_time_start: event.target.value || null })}
                      className="mt-1 w-full rounded-sm border border-black/15 bg-white px-3 py-2 text-sm text-text-main" />
                  </label>
                  <label className="text-xs text-text-light">最晚出发
                    <input type="time" value={criteria.departure_time_end ?? ''}
                      onChange={(event) => updateCriteria(currentSegment.segment_id, { departure_time_end: event.target.value || null })}
                      className="mt-1 w-full rounded-sm border border-black/15 bg-white px-3 py-2 text-sm text-text-main" />
                  </label>
                  <label className="text-xs text-text-light sm:col-span-2">席别
                    <select value={criteria.seat_type}
                      onChange={(event) => updateCriteria(currentSegment.segment_id, { seat_type: event.target.value })}
                      className="mt-1 w-full rounded-sm border border-black/15 bg-white px-3 py-2 text-sm text-text-main">
                      {['二等座', '一等座', '商务座', '硬座', '硬卧', '软卧', '无座'].map((seat) =>
                        <option key={seat} value={seat}>{seat}</option>)}
                    </select>
                  </label>
                  {filterError && <p className="sm:col-span-2 text-xs text-red-500">{filterError}</p>}
                  <div className="sm:col-span-2 flex flex-wrap justify-end gap-2">
                    <button type="button" onClick={() => handleRequery(true)} disabled={requerying}
                      className="rounded-sm border border-black/15 px-4 py-2 text-xs text-text-main disabled:opacity-50">恢复系统推荐</button>
                    <button type="button" onClick={() => handleRequery(false)} disabled={requerying}
                      className="rounded-sm bg-primary px-4 py-2 text-xs font-semibold text-white disabled:opacity-50">
                      {requerying ? '查询中…' : '重新查询本段'}
                    </button>
                  </div>
                </div>;
              })()}
            </div>
          )}
        </div>
      )}

      {/* 主体二：预览汇总（第 N+1 步，唯一提供【提交确认】的页面） */}
      {isPreview && (
        <div className="flex flex-col gap-3">
          {segments.map((segment, index) => {
            const train = findTrain(segment, selections[segment.segment_id]);
            return (
              <div
                key={segment.segment_id}
                className="rounded-md border border-black/10 bg-white/70 p-4"
              >
                <div className="mb-2 flex items-center justify-between">
                  <span className="text-sm font-semibold text-text-serif">
                    第 {index + 1} 段 · {segment.from} → {segment.to}
                  </span>
                  <span className="text-xs text-text-light">
                    {segment.date}
                    {segment.queried_at ? ` · 查询于 ${segment.queried_at}` : ''}
                  </span>
                </div>
                {train ? (
                  <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-sm text-text-main">
                    <span className="font-serif font-bold text-text-serif">
                      {train.trainNo}
                    </span>
                    <span>
                      {train.startStation} {train.startTime} → {train.endStation}{' '}
                      {train.endTime}
                    </span>
                    <span className="text-xs text-text-light">历时 {train.duration}</span>
                    <span className="ml-auto text-xs text-text-light">{train.seatType}</span>
                    <span className="text-xs font-semibold text-accent">¥{train.price}</span>
                  </div>
                ) : segment.train_list.length === 0 ? (
                  /* 空段：非错误——按"可跳过"处理（提交时不回传该段，后端以占位文案放行） */
                  <p className="text-xs text-amber-600">
                    {segment.query_message || '该段暂无可提交班次，请返回并调整查询条件'}
                  </p>
                ) : (
                  <p className="text-xs text-red-500">
                    该段尚未选择车次，请返回上一步补选
                  </p>
                )}
              </div>
            );
          })}

          {/* 合计票价（仅汇总后端已返回的 price） */}
          <div className="flex items-center justify-between rounded-md bg-primary/5 px-4 py-3 text-sm">
            <span className="text-text-serif">合计票价（单人）</span>
            <span className="font-semibold text-accent">¥{pickedTotal}</span>
          </div>
        </div>
      )}

      {/* 底部操作区：上一步 / 下一步·预览全部行程 / 提交确认 */}
      <footer className="mt-6 flex items-center justify-between gap-3 border-t border-black/5 pt-4">
        <button
          type="button"
          onClick={handlePrev}
          disabled={submitting || submitted || (!isPreview && stepIndex <= 0)}
          className="rounded-sm border border-black/15 px-5 py-2 text-sm text-text-main transition-colors duration-200 hover:border-primary hover:text-primary disabled:cursor-not-allowed disabled:opacity-40 disabled:hover:border-black/15 disabled:hover:text-text-main"
        >
          <i className="fa-solid fa-chevron-left mr-1.5" />
          上一步
        </button>

        {isPreview ? (
          <button
            type="button"
            onClick={handleSubmit}
            disabled={!canSubmit}
            className="rounded-sm bg-accent px-6 py-2 text-sm font-semibold text-white transition-colors duration-200 hover:bg-accent-hover disabled:cursor-not-allowed disabled:bg-[#ccc]"
          >
            {submitted ? (
              <>
                <i className="fa-solid fa-check mr-1.5" /> 已提交
              </>
            ) : submitting ? (
              <>
                <i className="fa-solid fa-spinner fa-spin mr-1.5" /> 提交中...
              </>
            ) : (
              <>
                <i className="fa-solid fa-paper-plane mr-1.5" /> 提交确认
              </>
            )}
          </button>
        ) : (
          <button
            type="button"
            onClick={handleNext}
            disabled={!currentSelection}
            className="rounded-sm bg-primary px-6 py-2 text-sm font-semibold text-white transition-colors duration-200 hover:bg-primary-light disabled:cursor-not-allowed disabled:bg-[#ccc]"
          >
            {isLastStep ? '预览全部行程' : '下一步'}
            <i className="fa-solid fa-chevron-right ml-1.5" />
          </button>
        )}
      </footer>
    </section>
  );
}

export default memo(TrainMultiSegment);
