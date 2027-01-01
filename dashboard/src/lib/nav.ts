export type NavItem = { href: string; label: string; description: string };

export const NAV_ITEMS: NavItem[] = [
  { href: "/", label: "Overview", description: "Health, recent runs, summary." },
  { href: "/projects", label: "Connected Projects", description: "Connect and inspect local projects." },
  { href: "/analysis", label: "Project Analysis", description: "Structure, routes, surfaces, tests." },
  { href: "/test-cases", label: "Test Cases", description: "Discovered and recommended cases." },
  { href: "/test-suite", label: "Test Suite", description: "Generate, validate, promote and execute generated tests." },
  { href: "/execution", label: "Test Execution", description: "Run tests and watch progress." },
  { href: "/errors", label: "Error Explorer", description: "Failures and captured evidence." },
  { href: "/localization", label: "Fault Localization", description: "Ranked suspects and explanations." },
  { href: "/history", label: "Execution History", description: "Runs, regressions, comparisons." },
  { href: "/reports", label: "Reports", description: "Exportable evidence and summaries." },
  { href: "/diagnose", label: "Diagnose", description: "Development-time source, backend, HTTP, and browser monitoring." },
  { href: "/logs", label: "Live System Logs", description: "Streaming structured logs." },
  { href: "/settings", label: "Settings", description: "Ports, data, redaction, retention." },
];
