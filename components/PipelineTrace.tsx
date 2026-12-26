import type { ServiceHealth, ServiceState } from "@/lib/api";

const colors: Record<ServiceState, string> = {
  online: "var(--success)",
  offline: "var(--danger)",
  unknown: "var(--text-muted)",
  inline: "var(--info)",
};

export default function PipelineTrace({ api, services }: {
  api: ServiceState;
  services: ServiceHealth | null;
}) {
  const checks: Record<string, ServiceState> = {
    api,
    redis: services?.redis ?? "unknown",
    worker: services?.worker ?? "unknown",
    beat: services?.beat ?? "unknown",
    db: services?.database ?? "unknown",
  };
  return (
    <ul aria-label="Service health" className="flex flex-wrap gap-x-4 gap-y-2">
      {Object.entries(checks).map(([service, state]) => (
        <li key={service} className="mono flex items-center gap-1.5 text-[11px]" style={{ color: "var(--text-secondary)" }}>
          <span className="w-1.5 h-1.5 rounded-full" style={{ background: colors[state] }} />
          {service} {state}
        </li>
      ))}
    </ul>
  );
}
