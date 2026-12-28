// Saved cells may still carry the retired switch. Exercise both values
// against the same player and compare with a newly placed cell.
import assert from "node:assert/strict";
import render from "../client.js";

const player = {
  state: "playing", title: "Across the Tide", art_url: "/cover.jpg",
  media_position: 60, media_duration: 240, position_pct: 25,
};
function markup(options, data = player) {
  const shadow = {};
  render(shadow, { data, cell: { options } });
  return shadow.innerHTML;
}

const current = markup({});
for (const show_waveform of [true, false]) {
  assert.equal(markup({ show_waveform }), current);
}
assert.doesNotMatch(current, /waveform|<svg/i);
assert.match(current, /src="\/cover.jpg"/);
assert.match(current, /width:25\.0%/);
assert.match(current, /1:00/);
assert.match(current, /4:00/);
assert.doesNotMatch(markup({ show_progress: false }), /img-progress/);
assert.doesNotMatch(markup({}, { ...player, media_position: null }), /img-progress/);
