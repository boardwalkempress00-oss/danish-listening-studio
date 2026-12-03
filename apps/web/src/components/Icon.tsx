/** Small stroke icons (24×24 grid), decorative: the button carries the accessible label. */
const PATHS = {
  play: "M7 4.5v15l12.5-7.5z",
  pause: "M7 4.5h3.5v15H7zM13.5 4.5H17v15h-3.5z",
  back: "M11 6.5 5 12l6 5.5M18.5 6.5 12.5 12l6 5.5",
  forward: "M13 6.5 19 12l-6 5.5M5.5 6.5l6 5.5-6 5.5",
  previous: "M6 5v14M18 5.5 9.5 12l8.5 6.5z",
  next: "M18 5v14M6 5.5l8.5 6.5L6 18.5z",
  repeat: "M4 11V9a3 3 0 0 1 3-3h11l-3-3M20 13v2a3 3 0 0 1-3 3H6l3 3",
  scroll: "M12 4v16M7 15l5 5 5-5M7 9l5-5 5 5",
  translate: "M4 5h9M8.5 3v2M6 5c0 4 3 7 6 8M11 5c-1 4-4 7-7 8M13 21l4-10 4 10M14.5 17.5h5",
  download: "M12 4v11M7 10.5l5 5 5-5M5 20h14",
  check: "M5 12.5l4.5 4.5L19 7",
  trash: "M5 7h14M10 7V4.5h4V7M7 7l1 13h8l1-13",
  bookmark: "M7 4h10v16l-5-4-5 4z",
  search: "M10.5 17a6.5 6.5 0 1 0 0-13 6.5 6.5 0 0 0 0 13zM15.5 15.5 20 20",
  close: "M6 6l12 12M18 6 6 18",
  arrowLeft: "M19 12H5M11 6l-6 6 6 6",
  cloudOff: "M3 3l18 18M8 6.5A6 6 0 0 1 18 10a4 4 0 0 1 2 7M16 19H7a5 5 0 0 1-2-9.5",
  sync: "M4 12a8 8 0 0 1 14-5.3L20 9M20 4v5h-5M20 12a8 8 0 0 1-14 5.3L4 15M4 20v-5h5",
  sun: "M12 17a5 5 0 1 0 0-10 5 5 0 0 0 0 10zM12 1.5v2M12 20.5v2M4.2 4.2l1.4 1.4M18.4 18.4l1.4 1.4M1.5 12h2M20.5 12h2M4.2 19.8l1.4-1.4M18.4 5.6l1.4-1.4",
  moon: "M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z",
  auto: "M12 3a9 9 0 1 0 0 18zM12 3a9 9 0 0 1 0 18",
  edit: "M4 20h4L19 9l-4-4L4 16zM13.5 6.5l4 4",
  warning: "M12 3 2 20h20zM12 9.5v5M12 17.5v.5",
  library: "M5 4v16M10 4v16M15 4l4.5 15.5",
  device: "M7 2.5h10v19H7zM11 18.5h2",
} as const;

export type IconName = keyof typeof PATHS;

export function Icon({ name, size = 22 }: { name: IconName; size?: number }) {
  const filled = name === "play" || name === "pause" || name === "previous" || name === "next";
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      aria-hidden="true"
      focusable="false"
      fill={filled ? "currentColor" : "none"}
      stroke="currentColor"
      strokeWidth={filled ? 0 : 1.8}
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <path d={PATHS[name]} />
    </svg>
  );
}
