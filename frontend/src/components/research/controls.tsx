"use client";
import { useMemo } from "react";
import { Button } from "@/components/ui/button";
import { Field, Select } from "@/components/ui/field";
import { Badge } from "@/components/ui/misc";
import { NumberInput } from "@/components/ui/number-input";
import { cn, formatNumber } from "@/lib/format";
import type { TunableParam } from "@/lib/research-params";

/** One sweep axis as the controls hold it: which knob, and the range to walk. */
export interface Axis {
  id: string;
  min: number;
  max: number;
  step: number;
}

export const axisFor = (param: TunableParam | undefined): Axis | null =>
  param ? { id: param.id, min: param.min, max: param.max, step: param.step } : null;

/** `<optgroup>` buckets, in the order `discoverTunableParams` produced them. */
function groupParams(params: TunableParam[]): { group: string; items: TunableParam[] }[] {
  const groups: { group: string; items: TunableParam[] }[] = [];
  for (const param of params) {
    const last = groups[groups.length - 1];
    if (last && last.group === param.group) last.items.push(param);
    else groups.push({ group: param.group, items: [param] });
  }
  return groups;
}

/** Parameter picker plus its min/max/step, shared by the optimizer and walk-forward screens. */
export function AxisEditor({
  index,
  params,
  axis,
  param,
  count,
  onChange,
  onRemove,
}: {
  index: 1 | 2;
  params: TunableParam[];
  axis: Axis | null;
  param?: TunableParam;
  count: number;
  onChange: (axis: Axis | null) => void;
  onRemove?: () => void;
}) {
  const groups = useMemo(() => groupParams(params), [params]);
  if (!axis) return null;

  const select = (id: string) => onChange(axisFor(params.find((p) => p.id === id)));
  const patch = (next: Partial<Axis>) => onChange({ ...axis, ...next });

  return (
    <div className="rounded-xl border border-line bg-canvas/40 p-3">
      <div className="mb-2.5 flex items-center gap-2">
        <span className="font-mono text-[10px] font-medium uppercase tracking-[0.12em] text-faint">
          Parameter {index}
        </span>
        {param && (
          <span className="text-[11px] text-faint">
            now {formatNumber(param.current)}
            {!param.enabled && " · currently off"}
          </span>
        )}
        <span className="ml-auto flex items-center gap-2">
          <Badge tone={count < 2 ? "down" : "neutral"}>{count} steps</Badge>
          {onRemove && (
            <Button size="xs" variant="ghost" icon="x" title={`Remove parameter ${index}`} onClick={onRemove} />
          )}
        </span>
      </div>
      <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-[minmax(0,1fr)_5.5rem_5.5rem_5.5rem]">
        <Field label="Parameter" className="col-span-2 sm:col-span-1">
          <Select size="sm" value={axis.id} onChange={(e) => select(e.target.value)}>
            {groups.map((group) => (
              <optgroup key={group.group} label={group.group}>
                {group.items.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.label}
                  </option>
                ))}
              </optgroup>
            ))}
          </Select>
        </Field>
        <Field label="Min">
          <NumberInput
            size="sm"
            value={axis.min}
            onChange={(min) => patch({ min })}
            min={param?.hardMin}
            max={param?.hardMax}
            step={param?.step}
            integer={param?.integer}
          />
        </Field>
        <Field label="Max">
          <NumberInput
            size="sm"
            value={axis.max}
            onChange={(max) => patch({ max })}
            min={param?.hardMin}
            max={param?.hardMax}
            step={param?.step}
            integer={param?.integer}
          />
        </Field>
        <Field label="Step">
          <NumberInput
            size="sm"
            value={axis.step}
            onChange={(step) => patch({ step })}
            min={param?.integer ? 1 : 0.0001}
            step={param?.step}
            integer={param?.integer}
          />
        </Field>
      </div>
    </div>
  );
}

/** A compact labelled figure, used across every research results card. */
export function Metric({
  label,
  value,
  tone,
  title,
}: {
  label: string;
  value: string;
  tone?: "up" | "down";
  title?: string;
}) {
  return (
    <div className="min-w-0" title={title}>
      <dt className="font-mono text-[10px] uppercase tracking-[0.12em] text-faint">{label}</dt>
      <dd
        className={cn(
          "mt-0.5 truncate font-mono text-base font-semibold tabular-nums",
          tone === "up" ? "text-up" : tone === "down" ? "text-down" : "text-fg",
        )}
      >
        {value}
      </dd>
    </div>
  );
}
