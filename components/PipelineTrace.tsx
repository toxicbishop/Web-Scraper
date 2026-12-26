import { Icon } from "./Console";
import type { ServiceHealth, ServiceState } from "@/lib/api";

export default function PipelineTrace({ api, services }: {
  api: ServiceState;
  services?: ServiceHealth;
}) {
  const checks: Record<string, ServiceState> = {
    API: api, Redis: services?.redis ?? "unknown", Worker: services?.worker ?? "unknown",
    Beat: services?.beat ?? "unknown", Database: services?.database ?? "unknown",
  };
  return (
    <section className="services" aria-label="Service health">
      <h2 className="inline"><Icon name="pulse" />Service health</h2>
      {Object.entries(checks).map(([service, state]) => (
        <span className="inline" key={service}>
          <span className={"dot " + state} />{service} <small>{state}</small>
        </span>
      ))}
    </section>
  );
}
