export default function MaverickMark({ className = "", decorative = true }) {
  return (
    <img
      className={className}
      src="/maverick-mark.svg"
      alt={decorative ? "" : "Maverick"}
      aria-hidden={decorative ? "true" : undefined}
      draggable="false"
    />
  );
}
