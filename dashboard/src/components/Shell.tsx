import Link from "next/link";
import { NAV_ITEMS } from "@/lib/nav";

export function Shell({
  title,
  description,
  children,
}: {
  title: string;
  description: string;
  children?: React.ReactNode;
}) {
  return (
    <div className="min-h-screen flex">
      <aside className="w-72 border-r border-slate-200 bg-white p-4">
        <div className="mb-6">
          <div className="text-xs font-semibold uppercase tracking-wide text-slate-500">ATA</div>
          <div className="text-lg font-semibold">Testing Assistant</div>
          <div className="text-xs text-slate-500 mt-1">Local-first · explainable</div>
        </div>
        <nav className="space-y-1">
          {NAV_ITEMS.map((item) => (
            <Link
              key={item.href}
              href={item.href}
              className="block rounded px-3 py-2 text-sm hover:bg-slate-100 text-slate-700"
            >
              {item.label}
            </Link>
          ))}
        </nav>
      </aside>
      <main className="flex-1 p-8">
        <header className="mb-6">
          <h1 className="text-2xl font-semibold">{title}</h1>
          <p className="text-slate-600 mt-1">{description}</p>
        </header>
        {children}
      </main>
    </div>
  );
}
