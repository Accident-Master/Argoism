import React from "react";

const glyph = {
  expand:"M9 4H4v5m11-5h5v5M4 15v5h5m11-5v5h-5",
  shrink:"M4 9h5V4m6 0v5h5M4 15h5v5m6 0v-5h5",
  grid:"M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z",
  database:"M3 6a9 3.5 0 1 0 18 0 9 3.5 0 1 0-18 0M3 6v12c0 4.7 18 4.7 18 0V6M3 12c0 4.7 18 4.7 18 0",
  layers:"M2 7l10-5 10 5-10 5zM2 12l10 5 10-5M2 17l10 5 10-5",
  book:"M12 6Q8 3 2 5v15q6-2 10 1 4-3 10-1V5q-6-2-10 1v15",
  history:"M3 4v7h7M3 11a9 9 0 1 1 2 7M12 7v5l4 2",
  users:"M2 20v-2a5 5 0 0 1 5-5h3a5 5 0 0 1 5 5v2M8.5 3a3.5 3.5 0 1 0 0 7 3.5 3.5 0 1 0 0-7M16 3a3.5 3.5 0 0 1 0 7M18 13q4 1 4 6",
  settings:"M3 6h18M3 18h18M9 3v6m7 6v6",
  search:"M10 3a7 7 0 1 1 0 14 7 7 0 0 1 0-14M15 15l6 6",
  sidebar:"M3 4h18v16H3zM10 4v16",
  table:"M3 4h18v16H3zM3 9h18M3 14h18M9 9v11m6-11v11",
  folder:"M2 19V5q0-2 2-2h5l3 3h8q2 0 2 2v11q0 2-2 2H4q-2 0-2-2zM2 10h20",
  next:"M9 6l6 6-6 6", down:"M6 9l6 6 6-6", right:"M3 12h18m-7-7 7 7-7 7",left:"M21 12H3l7-7m-7 7 7 7",
  key:"M14 3a6 6 0 1 1-1 11L6 21H2v-4l7-7a6 6 0 0 1 5-7M16 8h.1",
  edit:"M4 16 17 3l4 4L8 20l-5 1zM13 7l4 4",
  cut:"M9 4v16M15 4v16M5 9l-3 3 3 3m14-6 3 3-3 3",
  drag:"M12 5v14M7 7l-5 5 5 5m10-10 5 5-5 5",check:"M4 12l5 5L20 6",
  branch:"M6 3a2 2 0 1 1 0 4 2 2 0 1 1 0-4M6 17a2 2 0 1 1 0 4 2 2 0 1 1 0-4M6 7v10M18 3a2 2 0 1 1 0 4 2 2 0 1 1 0-4M18 7c0 8-12 1-12 10",
  close:"M5 5l14 14M5 19 19 5",plus:"M4 12h16M12 4v16", pin:"M8 3h8l1 7 3 4H4l3-4zM12 14v8"
};
export function Icon({name,size=20,...rest}){
  return <svg aria-hidden="true" width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
    strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round" {...rest}><path d={glyph[name]}/></svg>
}
export function Logo({compact=false,dark=false}){
  const src=compact
    ?(dark?"./brand/derived/argoism-mark-white.svg":"./brand/derived/argoism-mark-black.svg")
    :(dark?"./brand/derived/argoism-wordmark-dark.svg":"./brand/derived/argoism-wordmark-light.svg");
  return <img className="argo-logo" src={src} width={compact?28:124} height={compact?28:34} alt={compact?"":"Argoism"} draggable="false"/>;
}
