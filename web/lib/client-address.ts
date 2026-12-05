import { isIP } from "node:net";

// The viewer's address behind CloudFront (D95; docs/plans/phase-7.md, "The contract").
// CloudFront sets CloudFront-Viewer-Address to the viewer's IP and source port, joined by
// a colon (an IPv6 address unbracketed), and a viewer cannot set it. The web passes the
// address alone on to the agent as X-Forwarded-For, and nothing else: not the browser's
// own X-Forwarded-For, not a list, not a name.

export const VIEWER_HEADER = "cloudfront-viewer-address";

/** The IP in a CloudFront-Viewer-Address value, without its port; null if malformed. */
export function addressFromViewerHeader(value: string | null): string | null {
  if (value === null) {
    return null;
  }
  const trimmed = value.trim();
  const colon = trimmed.lastIndexOf(":");
  if (colon <= 0) {
    return null;
  }
  const address = trimmed.slice(0, colon);
  const port = trimmed.slice(colon + 1);
  if (!/^\d{1,5}$/.test(port) || Number(port) > 65535) {
    return null;
  }
  return isIP(address) === 0 ? null : address;
}
