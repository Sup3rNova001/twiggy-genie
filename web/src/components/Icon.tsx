const paths = {
  chat: 'M21 11.5a9 9 0 0 1-12.8 8.2L3 21l1.3-5.2A9 9 0 1 1 21 11.5ZM8 10h8m-8 4h5',
  people:
    'M3 20v-2a5 5 0 0 1 5-5h2a5 5 0 0 1 5 5v2M9 3a3.5 3.5 0 1 0 .01 7A3.5 3.5 0 0 0 9 3Zm7 0a3.5 3.5 0 0 1 0 7m1 3q5 1 4 7',
  pin: 'M20 10q0 5-8 12-8-7-8-12a8 8 0 1 1 16 0ZM15 10a3 3 0 1 1-6 0 3 3 0 1 1 6 0Z',
  logout: 'M10 3H4v18h6m6-14 5 5-5 5m-8-5h13',
  bag: 'M4 7h16l1 14H3ZM8 9V6a4 4 0 0 1 8 0v3',
  mic: 'M9 5a3 3 0 0 1 6 0v6a3 3 0 0 1-6 0ZM5 10v1a7 7 0 0 0 14 0v-1m-7 8v4',
  sound: 'M3 9h4l6-5v16l-6-5H3Zm14-1q3 4 0 8m3-11q5 7 0 14',
  mute: 'M3 9h4l6-5v16l-6-5H3Zm14 1 5 5m0-5-5 5',
  plus: 'M5 12h14m-7-7v14',
  arrow: 'M4 12h16m-7-7 7 7-7 7',
  send: 'M12 20V4m-7 7 7-7 7 7',
  spice: 'M3 19c8 1 6-12 13-11 6 1 4 9-3 12q-6 2-10-1Zm14-10q0-6 5-6M12 10q5-1 6 5',
  leaf: 'M5 18C-1 7 15 7 20 3c2 16-6 21-15 15Zm-2 4 11-10',
  bowl: 'M2 12h20a10 9 0 0 1-20 0Zm7 9h6M7 8q2-1 0-4m5 4q2-1 0-5m5 5q2-1 0-4',
  clock: 'M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0ZM12 6v6l4 2',
  check: 'm4 12 5 5L20 6',
  down: 'm6 9 6 6 6-6',
  close: 'M6 6l12 12M18 6 6 18',
  link: 'M10 14a5 5 0 0 0 7 0l4-4a5 5 0 0 0-7-7l-2 2m2 5a5 5 0 0 0-7 0l-4 4a5 5 0 0 0 7 7l2-2',
  more: 'M5 12h.01M12 12h.01M19 12h.01',
  edit: 'M4 20h4L19 9l-4-4L4 16Zm9-13 4 4',
  trash: 'M4 7h16M10 11v6m4-6v6M6 7l1 13h10l1-13M9 7V4h6v3',
}

export function Icon({ name, size = 20 }: { name: keyof typeof paths; size?: number }) {
  return (
    <svg
      aria-hidden="true"
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <path d={paths[name]} />
    </svg>
  )
}

export function Brand() {
  return (
    <span className="brand" translate="no">
      <img src="/favicon.svg" alt="" width="38" height="38" />
      <span>
        Twiggy <em>Genie</em>
      </span>
    </span>
  )
}
