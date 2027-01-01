interface ServiceEndpoint {
  url: string;
  valid: boolean;
}

function serviceEndpoint(value: string | undefined, fallback: string): ServiceEndpoint {
  const configuredUrl = value?.trim() || fallback;
  try {
    const url = new URL(configuredUrl);
    if (
      !["http:", "https:"].includes(url.protocol) ||
      url.username ||
      url.password ||
      url.search ||
      url.hash
    ) {
      return { url: "Invalid URL configuration", valid: false };
    }
    return { url: url.toString().replace(/\/+$/, ""), valid: true };
  } catch {
    return { url: "Invalid URL configuration", valid: false };
  }
}

const grafana = serviceEndpoint(
  import.meta.env.VITE_GRAFANA_URL,
  "http://localhost:3000",
);
const prometheus = serviceEndpoint(
  import.meta.env.VITE_PROMETHEUS_URL,
  "http://localhost:9090",
);
const kibana = serviceEndpoint(
  import.meta.env.VITE_KIBANA_URL,
  "http://localhost:5601",
);

export const observabilityEndpoints = {
  grafana: {
    ...grafana,
    dashboardUrl: grafana.valid
      ? `${grafana.url}/d/lighthouse-event-pipeline/lighthouse-event-pipeline`
      : null,
  },
  prometheus: {
    ...prometheus,
    exploreUrl: prometheus.valid ? `${prometheus.url}/` : null,
  },
  kibana: {
    ...kibana,
    exploreUrl: kibana.valid ? `${kibana.url}/` : null,
  },
};
