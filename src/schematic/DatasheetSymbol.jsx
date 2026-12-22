import { getSensorMetrics } from "./geometry";

export default function DatasheetSymbol({ component }) {
  const {
    pins,
    bodyX,
    bodyY,
    bodyW,
    bodyH,
    pinSpacing,
    pinStartY,
    leftPinX1,
    leftPinX2,
    viewW,
    viewH,
  } = getSensorMetrics(component);

  return (
    <svg
      className="nano-svg"
      viewBox={`0 0 ${viewW} ${viewH}`}
      style={{
        width: `${viewW}px`,
        height: `${viewH}px`,
        overflow: "visible",
      }}
    >
      <text x={viewW / 2} y="24" className="nano-ref" textAnchor="middle" style={{ fontSize: "14px" }}>
        {component.ref || "U?"}
      </text>

      <text
        x={viewW / 2}
        y="42"
        textAnchor="middle"
        style={{ fill: "#1e293b", fontFamily: "Arial", fontSize: "12px", fontWeight: 700 }}
      >
        {component.name || "SENSOR"}
      </text>

      <rect x={bodyX} y={bodyY} width={bodyW} height={bodyH} className="nano-body-svg" />
      <circle cx={bodyX + 14} cy={bodyY + 14} r="5" fill="#991b1b" />

      {pins.map((pin, index) => {
        const y = pinStartY + index * pinSpacing;

        return (
          <g key={`${pin.number}-${pin.label}`}>
            <text
              x={leftPinX1 - 8}
              y={y}
              textAnchor="end"
              dominantBaseline="middle"
              style={{ fill: "#0000cc", fontFamily: "Arial", fontSize: "16px", fontWeight: 700 }}
            >
              {pin.number}
            </text>

            <line x1={leftPinX1} y1={y} x2={leftPinX2} y2={y} className="nano-pin-line-svg" />

            <text
              x={bodyX + 20}
              y={y}
              textAnchor="start"
              dominantBaseline="middle"
              style={{ fill: "#0000cc", fontFamily: "Arial", fontSize: "14px", fontWeight: 500 }}
            >
              {pin.label}
            </text>
          </g>
        );
      })}
    </svg>
  );
}