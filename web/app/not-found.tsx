import type { Metadata } from "next";
import Link from "next/link";

export const metadata: Metadata = { title: "Not found" };

export default function NotFound() {
  return (
    <>
      <h1>Not found</h1>
      <p>
        There is no such page. Try the <Link href="/">overview</Link>, <Link href="/how-its-built">how it&apos;s built</Link>{" "}
        or <Link href="/evaluation">the evaluation</Link>, or <Link href="/ask">ask a question</Link>.
      </p>
    </>
  );
}
