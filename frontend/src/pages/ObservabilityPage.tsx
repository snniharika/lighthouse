import {
  ExternalLink,
  Gauge,
  Search,
  Waypoints,
} from "lucide-react";
import type { LucideIcon } from "lucide-react";
import { Card, PageHeading } from "../components/ui";
import { observabilityEndpoints } from "../lib/observability";

interface ServiceCardProps {
  name: string;
  description: string;
  usage: string;
  endpoint: string;
  href: string | null;
  action: string;
  icon: LucideIcon;
  tone: "sage" | "blue" | "lavender";
  note?: string;
}

const services: ServiceCardProps[] = [
  {
    name: "Grafana",
    description: "Operational dashboards and visual monitoring for Lighthouse.",
    usage: "The Lighthouse Event Pipeline dashboard visualizes event throughput, processing latency, outbox state, retries, and worker failures.",
    endpoint: observabilityEndpoints.grafana.url,
    href: observabilityEndpoints.grafana.dashboardUrl,
    action: "Open Event Pipeline dashboard",
    icon: Gauge,
    tone: "sage",
  },
  {
    name: "Prometheus",
    description: "Collects and exposes Lighthouse application and worker metrics.",
    usage: "Explore the lighthouse-api and lighthouse-celery-worker scrape targets and query their available metrics.",
    endpoint: observabilityEndpoints.prometheus.url,
    href: observabilityEndpoints.prometheus.exploreUrl,
    action: "Open Prometheus",
    icon: Waypoints,
    tone: "blue",
  },
  {
    name: "Kibana",
    description: "Elasticsearch-backed tools for exploring indexed Lighthouse events.",
    usage: "Use Kibana to inspect Elasticsearch data and build event searches and visualizations.",
    endpoint: observabilityEndpoints.kibana.url,
    href: observabilityEndpoints.kibana.exploreUrl,
    action: "Open Kibana",
    icon: Search,
    tone: "lavender",
    note: "No Kibana data view is provisioned by this project. Configure a data view in Kibana before using Discover.",
  },
];

export function ObservabilityPage() {
  return (
    <>
      <PageHeading
        eyebrow="Service integrations"
        title="Observability"
        description="Open the monitoring and event-exploration tools configured for your Lighthouse environment."
      />
      <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
        {services.map((service) => (
          <ServiceCard key={service.name} {...service} />
        ))}
      </div>
      <p className="mt-5 text-xs leading-5 text-muted">
        These are configured entry points only; this page does not check service availability.
        Service links open separately and do not use your Lighthouse session.
      </p>
    </>
  );
}

function ServiceCard({
  name,
  description,
  usage,
  endpoint,
  href,
  action,
  icon: Icon,
  tone,
  note,
}: ServiceCardProps) {
  return (
    <Card className="flex h-full flex-col p-5 sm:p-6">
      <div className="flex items-start gap-4">
        <div className={`metric-icon metric-card-${tone} shrink-0`}>
          <Icon size={20} />
        </div>
        <div className="min-w-0">
          <p className="eyebrow">Configured entry point</p>
          <h2 className="mt-1 text-xl font-semibold text-main">{name}</h2>
        </div>
      </div>
      <p className="mt-5 text-sm font-medium leading-6 text-main">{description}</p>
      <p className="mt-2 flex-1 text-sm leading-6 text-muted">{usage}</p>
      <div className="mt-5 rounded-xl bg-subtle px-3.5 py-3">
        <p className="text-[11px] font-semibold uppercase tracking-wide text-muted">Endpoint</p>
        <p className="mt-1 break-all font-mono text-xs text-main">{endpoint}</p>
      </div>
      {note && (
        <p className="mt-3 rounded-xl border border-line px-3.5 py-3 text-xs leading-5 text-muted">
          {note}
        </p>
      )}
      <div className="mt-5">
        {href ? (
          <a
            className="btn-primary w-full"
            href={href}
            target="_blank"
            rel="noopener noreferrer"
          >
            {action} <ExternalLink size={15} />
          </a>
        ) : (
          <button type="button" className="btn-secondary w-full" disabled>
            Set a valid service URL
          </button>
        )}
      </div>
    </Card>
  );
}
