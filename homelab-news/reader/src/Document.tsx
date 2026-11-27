import type { ParentProps } from "solid-js";
import { HydrationScript } from "@solidjs/web";

/** Static document shell emitted by the build (start-mode client posture). */
export default function Document(props: ParentProps) {
  return (
    <html lang="en">
      <head>
        <meta charset="utf-8" />
        <meta name="viewport" content="width=device-width, initial-scale=1" />
        <link rel="icon" href="/favicon.svg" type="image/svg+xml" />
        <title>The Sketchy As Fuckistan Times</title>
        <HydrationScript />
      </head>
      <body>{props.children}</body>
    </html>
  );
}
