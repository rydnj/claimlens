"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

// The app's sections, the current one marked for assistive technology and underlined.
// A trace belongs to an answer, so it marks none.

const SECTIONS = [
  { href: "/", label: "Overview" },
  { href: "/ask", label: "Ask" },
  { href: "/evaluation", label: "Evaluation" },
  { href: "/how-its-built", label: "How it's built" },
] as const;

export function NavLinks() {
  const path = usePathname();
  return (
    <nav className="sections" aria-label="Sections">
      {SECTIONS.map((section) => {
        const current = section.href === "/" ? path === "/" : path === section.href || path.startsWith(`${section.href}/`);
        return (
          <Link key={section.href} href={section.href} aria-current={current ? "page" : undefined}>
            {section.label}
          </Link>
        );
      })}
    </nav>
  );
}
