// The native screen editor. The picture is the device's own renderer (tn.js,
// tesserae-native compiled to WebAssembly); this file is everything around it:
// a palette, handles drawn over the picture to move and size a component on
// the page's grid, and a panel for what the selected component shows.
//
// The scene document is the model. A component the editor makes gets an id and
// owns the keys that start with it: its values ("<id>", "<id>_target"), their
// sources, and its actions ("<id>.tap"). A scene written by hand keeps its own
// keys; the editor moves and edits such nodes without renaming anything.
// The renderer is asked for with this script's own version, so a new build of it
// is not answered from the browser's cache of the old one.
const version = new URL(import.meta.url).search;
const facesUI = await import("./native_face.js" + version);
const { spanOf, fitsGrid, vacancy, arrangeGrid, planSlot, panelLayouts } = await import(
  "./grid.js" + version
);
const { default: createTnModule } = await import("./tn.js" + version);
const createTn = () =>
  createTnModule({ locateFile: (file) => new URL(file + version, import.meta.url).href });

const root = document.querySelector("[data-ne]");
const $ = (name) => root.querySelector(`[data-ne-${name}]`);
const urls = {
  scene: root.dataset.sceneUrl,
  values: root.dataset.valuesUrl,
  entities: root.dataset.entitiesUrl,
  enabled: root.dataset.enabledUrl,
  preview: root.dataset.previewUrl,
  picture: root.dataset.pictureUrl,
  tesserae: root.dataset.tesseraeUrl,
  widgetData: root.dataset.widgetDataUrl,
  touches: root.dataset.touchesUrl,
  upload: root.dataset.uploadUrl,
  warnings: root.dataset.warningsUrl,
};
// Previewing a different board only changes the browser's rendering surface.
function previewSize() {
  const option = $("glass").selectedOptions[0]?.dataset;
  const profile = option?.width ? option : root.dataset;
  const size = [Number(profile.width ?? profile.glassW), Number(profile.height ?? profile.glassH)];
  const grid = [Number(profile.cols), Number(profile.rows)];
  if (doc?.orientation === "portrait") {
    size.reverse();
    grid.reverse();
  }
  return { size, grid };
}
let W = Number(root.dataset.glassW),
  H = Number(root.dataset.glassH);
const canvas = $("canvas"),
  ctx = canvas.getContext("2d"),
  overlay = $("overlay");

// The icons the renderer carries: every Phosphor icon (tesserae-native/assets/fonts/build_icons.py).
const ICONS =
  `acorn activity address-book address-book-tabs air-traffic-control airplane airplane-in-flight airplane-landing
airplane-takeoff airplane-taxiing airplane-tilt airplay alarm alien align-bottom align-bottom-simple
align-center-horizontal align-center-horizontal-simple align-center-vertical align-center-vertical-simple
align-left align-left-simple align-right align-right-simple align-top align-top-simple amazon-logo ambulance
anchor anchor-simple android-logo angle angular-logo aperture app-store-logo app-window apple-logo
apple-podcasts-logo approximate-equals archive archive-box archive-tray armchair arrow-arc-left arrow-arc-right
arrow-bend-double-up-left arrow-bend-double-up-right arrow-bend-down-left arrow-bend-down-right
arrow-bend-left-down arrow-bend-left-up arrow-bend-right-down arrow-bend-right-up arrow-bend-up-left
arrow-bend-up-right arrow-circle-down arrow-circle-down-left arrow-circle-down-right arrow-circle-left
arrow-circle-right arrow-circle-up arrow-circle-up-left arrow-circle-up-right arrow-clockwise
arrow-counter-clockwise arrow-down arrow-down-left arrow-down-right arrow-elbow-down-left arrow-elbow-down-right
arrow-elbow-left arrow-elbow-left-down arrow-elbow-left-up arrow-elbow-right arrow-elbow-right-down
arrow-elbow-right-up arrow-elbow-up-left arrow-elbow-up-right arrow-fat-down arrow-fat-left arrow-fat-line-down
arrow-fat-line-left arrow-fat-line-right arrow-fat-line-up arrow-fat-lines-down arrow-fat-lines-left
arrow-fat-lines-right arrow-fat-lines-up arrow-fat-right arrow-fat-up arrow-left arrow-line-down
arrow-line-down-left arrow-line-down-right arrow-line-left arrow-line-right arrow-line-up arrow-line-up-left
arrow-line-up-right arrow-right arrow-square-down arrow-square-down-left arrow-square-down-right arrow-square-in
arrow-square-left arrow-square-out arrow-square-right arrow-square-up arrow-square-up-left arrow-square-up-right
arrow-u-down-left arrow-u-down-right arrow-u-left-down arrow-u-left-up arrow-u-right-down arrow-u-right-up
arrow-u-up-left arrow-u-up-right arrow-up arrow-up-left arrow-up-right arrows-clockwise arrows-counter-clockwise
arrows-down-up arrows-horizontal arrows-in arrows-in-cardinal arrows-in-line-horizontal arrows-in-line-vertical
arrows-in-simple arrows-left-right arrows-merge arrows-out arrows-out-cardinal arrows-out-line-horizontal
arrows-out-line-vertical arrows-out-simple arrows-split arrows-vertical article article-medium article-ny-times
asclepius asterisk asterisk-simple at atom avocado axe baby baby-carriage backpack backspace bag bag-simple
balloon bandaids bank barbell barcode barn barricade baseball baseball-cap baseball-helmet basket basketball
bathtub battery-charging battery-charging-vertical battery-empty battery-full battery-high battery-low
battery-medium battery-plus battery-plus-vertical battery-vertical-empty battery-vertical-full
battery-vertical-high battery-vertical-low battery-vertical-medium battery-warning battery-warning-vertical
beach-ball beanie bed beer-bottle beer-stein behance-logo bell bell-ringing bell-simple bell-simple-ringing
bell-simple-slash bell-simple-z bell-slash bell-z belt bezier-curve bicycle binary binoculars biohazard bird
blueprint bluetooth bluetooth-connected bluetooth-slash bluetooth-x boat bomb bone book book-bookmark book-open
book-open-text book-open-user bookmark bookmark-simple bookmarks bookmarks-simple books boot boules bounding-box
bowl-food bowl-steam bowling-ball box-arrow-down box-arrow-up boxing-glove brackets-angle brackets-curly
brackets-round brackets-square brain brandy bread bridge briefcase briefcase-metal broadcast broom browser
browsers bug bug-beetle bug-droid building building-apartment building-office buildings bulldozer bus butterfly
cable-car cactus caduceus cake calculator calendar calendar-blank calendar-check calendar-dot calendar-dots
calendar-heart calendar-minus calendar-plus calendar-slash calendar-star calendar-x call-bell camera camera-plus
camera-rotate camera-slash campfire car car-battery car-profile car-simple cardholder cards cards-three
caret-circle-double-down caret-circle-double-left caret-circle-double-right caret-circle-double-up
caret-circle-down caret-circle-left caret-circle-right caret-circle-up caret-circle-up-down caret-double-down
caret-double-left caret-double-right caret-double-up caret-down caret-left caret-line-down caret-line-left
caret-line-right caret-line-up caret-right caret-up caret-up-down carrot cash-register cassette-tape
castle-turret cat cell-signal-full cell-signal-high cell-signal-low cell-signal-medium cell-signal-none
cell-signal-slash cell-signal-x cell-tower certificate chair chalkboard chalkboard-simple chalkboard-teacher
champagne charging-station chart-bar chart-bar-horizontal chart-donut chart-line chart-line-down chart-line-up
chart-pie chart-pie-slice chart-polar chart-scatter chat chat-centered chat-centered-dots chat-centered-slash
chat-centered-text chat-circle chat-circle-dots chat-circle-slash chat-circle-text chat-dots chat-slash
chat-teardrop chat-teardrop-dots chat-teardrop-slash chat-teardrop-text chat-text chats chats-circle
chats-teardrop check check-circle check-fat check-square check-square-offset checkerboard checks cheers cheese
chef-hat cherries church cigarette cigarette-slash circle circle-dashed circle-half circle-half-tilt
circle-notch circle-wavy circle-wavy-check circle-wavy-question circle-wavy-warning circles-four circles-three
circles-three-plus circuitry city clipboard clipboard-text clock clock-afternoon clock-clockwise clock-countdown
clock-counter-clockwise clock-user closed-captioning cloud cloud-arrow-down cloud-arrow-up cloud-check cloud-fog
cloud-lightning cloud-moon cloud-rain cloud-slash cloud-snow cloud-sun cloud-warning cloud-x clover club
coat-hanger coda-logo code code-block code-simple codepen-logo codesandbox-logo coffee coffee-bean coin
coin-vertical coins columns columns-plus-left columns-plus-right command compass compass-rose compass-tool
computer-tower confetti contactless-payment control cookie cooking-pot copy copy-simple copyleft copyright
corners-in corners-out couch court-basketball cow cowboy-hat cpu crane crane-tower credit-card cricket crop
cross crosshair crosshair-simple crown crown-cross crown-simple cube cube-focus cube-transparent currency-btc
currency-circle-dollar currency-cny currency-dollar currency-dollar-simple currency-eth currency-eur
currency-gbp currency-inr currency-jpy currency-krw currency-kzt currency-ngn currency-rub cursor cursor-click
cursor-text cylinder database desk desktop desktop-tower detective dev-to-logo device-mobile
device-mobile-camera device-mobile-slash device-mobile-speaker device-rotate device-tablet device-tablet-camera
device-tablet-speaker devices diamond diamonds-four dice-five dice-four dice-one dice-six dice-three dice-two
disc disco-ball discord-logo divide dna dog door door-open dot dot-outline dots-nine dots-six dots-six-vertical
dots-three dots-three-circle dots-three-circle-vertical dots-three-outline dots-three-outline-vertical
dots-three-vertical download download-simple dress dresser dribbble-logo drone drop drop-half drop-half-bottom
drop-simple drop-slash dropbox-logo ear ear-slash egg egg-crack eject eject-simple elevator empty engine
envelope envelope-open envelope-simple envelope-simple-open equalizer equals eraser escalator-down escalator-up
exam exclamation-mark exclude exclude-square export eye eye-closed eye-slash eyedropper eyedropper-sample
eyeglasses eyes face-mask facebook-logo factory faders faders-horizontal fallout-shelter fan farm fast-forward
fast-forward-circle feather fediverse-logo figma-logo file file-archive file-arrow-down file-arrow-up file-audio
file-c file-c-sharp file-cloud file-code file-cpp file-css file-csv file-dashed file-doc file-dotted file-html
file-image file-ini file-jpg file-js file-jsx file-lock file-magnifying-glass file-md file-minus file-pdf
file-plus file-png file-ppt file-py file-rs file-search file-sql file-svg file-text file-ts file-tsx file-txt
file-video file-vue file-x file-xls file-zip files film-reel film-script film-slate film-strip fingerprint
fingerprint-simple finn-the-human fire fire-extinguisher fire-simple fire-truck first-aid first-aid-kit fish
fish-simple flag flag-banner flag-banner-fold flag-checkered flag-pennant flame flashlight flask flip-horizontal
flip-vertical floppy-disk floppy-disk-back flow-arrow flower flower-lotus flower-tulip flying-saucer folder
folder-dashed folder-dotted folder-lock folder-minus folder-notch folder-notch-minus folder-notch-open
folder-notch-plus folder-open folder-plus folder-simple folder-simple-dashed folder-simple-dotted
folder-simple-lock folder-simple-minus folder-simple-plus folder-simple-star folder-simple-user folder-star
folder-user folders football football-helmet footprints fork-knife four-k frame-corners framer-logo function
funnel funnel-simple funnel-simple-x funnel-x game-controller garage gas-can gas-pump gauge gavel gear gear-fine
gear-six gender-female gender-intersex gender-male gender-neuter gender-nonbinary gender-transgender ghost gif
gift git-branch git-commit git-diff git-fork git-merge git-pull-request github-logo gitlab-logo
gitlab-logo-simple globe globe-hemisphere-east globe-hemisphere-west globe-simple globe-simple-x globe-stand
globe-x goggles golf goodreads-logo google-cardboard-logo google-chrome-logo google-drive-logo google-logo
google-photos-logo google-play-logo google-podcasts-logo gps gps-fix gps-slash gradient graduation-cap grains
grains-slash graph graphics-card greater-than greater-than-or-equal grid-four grid-nine guitar hair-dryer
hamburger hammer hand hand-arrow-down hand-arrow-up hand-coins hand-deposit hand-eye hand-fist hand-grabbing
hand-heart hand-palm hand-peace hand-pointing hand-soap hand-swipe-left hand-swipe-right hand-tap hand-waving
hand-withdraw handbag handbag-simple hands-clapping hands-praying handshake hard-drive hard-drives hard-hat hash
hash-straight head-circuit headlights headphones headset heart heart-break heart-half heart-straight
heart-straight-break heartbeat hexagon high-definition high-heel highlighter highlighter-circle hockey hoodie
horse hospital hourglass hourglass-high hourglass-low hourglass-medium hourglass-simple hourglass-simple-high
hourglass-simple-low hourglass-simple-medium house house-line house-simple hurricane ice-cream
identification-badge identification-card image image-broken image-square images images-square infinity info
instagram-logo intersect intersect-square intersect-three intersection invoice island jar jar-label jeep
joystick kanban key key-return keyboard keyhole knife ladder ladder-simple lamp lamp-pendant laptop lasso
lastfm-logo layout leaf lectern lego lego-smiley lemniscate less-than less-than-or-equal letter-circle-h
letter-circle-p letter-circle-v lifebuoy lightbulb lightbulb-filament lighthouse lightning lightning-a
lightning-slash line-segment line-segments line-vertical link link-break link-simple link-simple-break
link-simple-horizontal link-simple-horizontal-break linkedin-logo linktree-logo linux-logo list list-bullets
list-checks list-dashes list-heart list-magnifying-glass list-numbers list-plus list-star lock lock-key
lock-key-open lock-laminated lock-laminated-open lock-open lock-simple lock-simple-open lockers log magic-wand
magnet magnet-straight magnifying-glass magnifying-glass-minus magnifying-glass-plus mailbox map-pin
map-pin-area map-pin-line map-pin-plus map-pin-simple map-pin-simple-area map-pin-simple-line map-trifold
markdown-logo marker-circle martini mask-happy mask-sad mastodon-logo math-operations matrix-logo medal
medal-military medium-logo megaphone megaphone-simple member-of memory messenger-logo meta-logo meteor metronome
microphone microphone-slash microphone-stage microscope microsoft-excel-logo microsoft-outlook-logo
microsoft-powerpoint-logo microsoft-teams-logo microsoft-word-logo minus minus-circle minus-square money
money-wavy monitor monitor-arrow-up monitor-play moon moon-stars moped moped-front mosque motorcycle mountains
mouse mouse-left-click mouse-middle-click mouse-right-click mouse-scroll mouse-simple music-note
music-note-simple music-notes music-notes-minus music-notes-plus music-notes-simple navigation-arrow needle
network network-slash network-x newspaper newspaper-clipping not-equals not-member-of not-subset-of
not-superset-of notches note note-blank note-pencil notebook notepad notification notion-logo nuclear-plant
number-circle-eight number-circle-five number-circle-four number-circle-nine number-circle-one
number-circle-seven number-circle-six number-circle-three number-circle-two number-circle-zero number-eight
number-five number-four number-nine number-one number-seven number-six number-square-eight number-square-five
number-square-four number-square-nine number-square-one number-square-seven number-square-six
number-square-three number-square-two number-square-zero number-three number-two number-zero numpad nut
ny-times-logo octagon office-chair onigiri open-ai-logo option orange orange-slice oven package paint-brush
paint-brush-broad paint-brush-household paint-bucket paint-roller palette panorama pants paper-plane
paper-plane-right paper-plane-tilt paperclip paperclip-horizontal parachute paragraph parallelogram park
password path patreon-logo pause pause-circle paw-print paypal-logo peace pen pen-nib pen-nib-straight pencil
pencil-circle pencil-line pencil-ruler pencil-simple pencil-simple-line pencil-simple-slash pencil-slash
pentagon pentagram pepper percent person person-arms-spread person-simple person-simple-bike
person-simple-circle person-simple-hike person-simple-run person-simple-ski person-simple-snowboard
person-simple-swim person-simple-tai-chi person-simple-throw person-simple-walk perspective phone phone-call
phone-disconnect phone-incoming phone-list phone-outgoing phone-pause phone-plus phone-slash phone-transfer
phone-x phosphor-logo pi piano-keys picnic-table picture-in-picture piggy-bank pill ping-pong pint-glass
pinterest-logo pinwheel pipe pipe-wrench pix-logo pizza placeholder planet plant play play-circle play-pause
playlist plug plug-charging plugs plugs-connected plus plus-circle plus-minus plus-square poker-chip police-car
polygon popcorn popsicle potted-plant power prescription presentation presentation-chart printer prohibit
prohibit-inset projector-screen projector-screen-chart pulse push-pin push-pin-simple push-pin-simple-slash
push-pin-slash puzzle-piece qr-code question question-mark queue quotes rabbit racquet radical radio
radio-button radioactive rainbow rainbow-cloud ranking read-cv-logo receipt receipt-x record rectangle
rectangle-dashed recycle reddit-logo repeat repeat-once replit-logo resize rewind rewind-circle road-horizon
robot rocket rocket-launch rows rows-plus-bottom rows-plus-top rss rss-simple rug ruler sailboat scales scan
scan-smiley scissors scooter screencast screwdriver scribble scribble-loop scroll seal seal-check seal-percent
seal-question seal-warning seat seatbelt security-camera selection selection-all selection-background
selection-foreground selection-inverse selection-plus selection-slash shapes share share-fat share-network
shield shield-check shield-checkered shield-chevron shield-plus shield-slash shield-star shield-warning
shipping-container shirt-folded shooting-star shopping-bag shopping-bag-open shopping-cart shopping-cart-simple
shovel shower shrimp shuffle shuffle-angular shuffle-simple sidebar sidebar-simple sigma sign-in sign-out
signature signpost sim-card siren sketch-logo skip-back skip-back-circle skip-forward skip-forward-circle skull
skype-logo slack-logo sliders sliders-horizontal slideshow smiley smiley-angry smiley-blank smiley-meh
smiley-melting smiley-nervous smiley-sad smiley-sticker smiley-wink smiley-x-eyes snapchat-logo sneaker
sneaker-move snowflake soccer-ball sock solar-panel solar-roof sort-ascending sort-descending soundcloud-logo
spade sparkle speaker-hifi speaker-high speaker-low speaker-none speaker-simple-high speaker-simple-low
speaker-simple-none speaker-simple-slash speaker-simple-x speaker-slash speaker-x speedometer sphere spinner
spinner-ball spinner-gap spiral split-horizontal split-vertical spotify-logo spray-bottle square square-half
square-half-bottom square-logo square-split-horizontal square-split-vertical squares-four stack stack-minus
stack-overflow-logo stack-plus stack-simple stairs stamp standard-definition star star-and-crescent star-four
star-half star-of-david steam-logo steering-wheel steps stethoscope sticker stool stop stop-circle storefront
strategy stripe-logo student subset-of subset-proper-of subtitles subtitles-slash subtract subtract-square
subway suitcase suitcase-rolling suitcase-simple sun sun-dim sun-horizon sunglasses superset-of
superset-proper-of swap swatches swimming-pool sword synagogue syringe t-shirt table tabs tag tag-chevron
tag-simple target taxi tea-bag telegram-logo television television-simple tennis-ball tent terminal
terminal-window test-tube text-a-underline text-aa text-align-center text-align-justify text-align-left
text-align-right text-b text-bolder text-columns text-h text-h-five text-h-four text-h-one text-h-six
text-h-three text-h-two text-indent text-italic text-outdent text-strikethrough text-subscript text-superscript
text-t text-t-slash text-underline textbox thermometer thermometer-cold thermometer-hot thermometer-simple
threads-logo three-d thumbs-down thumbs-up ticket tidal-logo tiktok-logo tilde timer tip-jar tipi tire
toggle-left toggle-right toilet toilet-paper toolbox tooth tornado tote tote-simple towel tractor trademark
trademark-registered traffic-cone traffic-sign traffic-signal train train-regional train-simple tram translate
trash trash-simple tray tray-arrow-down tray-arrow-up treasure-chest tree tree-evergreen tree-palm
tree-structure tree-view trend-down trend-up triangle triangle-dashed trolley trolley-suitcase trophy truck
truck-trailer tumblr-logo twitch-logo twitter-logo umbrella umbrella-simple union unite unite-square upload
upload-simple usb user user-check user-circle user-circle-check user-circle-dashed user-circle-gear
user-circle-minus user-circle-plus user-focus user-gear user-list user-minus user-plus user-rectangle user-sound
user-square user-switch users users-four users-three van vault vector-three vector-two vibrate video
video-camera video-camera-slash video-conference vignette vinyl-record virtual-reality virus visor voicemail
volleyball wall wallet warehouse warning warning-circle warning-diamond warning-octagon washing-machine watch
wave-sawtooth wave-sine wave-square wave-triangle waveform waveform-slash waves webcam webcam-slash
webhooks-logo wechat-logo whatsapp-logo wheelchair wheelchair-motion wifi-high wifi-low wifi-medium wifi-none
wifi-slash wifi-x wind windmill windows-logo wine wrench x x-circle x-logo x-square yarn yin-yang youtube-logo`.split(
    /\s+/
  );

const text = (prop, label, placeholder = "") => ({ prop, label, kind: "text", placeholder });
const number = (prop, label, fallback) => ({ prop, label, kind: "number", fallback });
const choice = (prop, label, options) => ({ prop, label, kind: "choice", options });
const flag = (prop, label, fallback) => ({ prop, label, kind: "flag", fallback });

// What a component is to the editor. `keys`: the node's value properties, each
// with the suffix of its key and the value shown until something sets it.
const TYPES = {
  value: {
    name: "Value",
    ui: "hash",
    group: "show",
    span: [1, 1],
    node: { label: "Value", icon: "gauge" },
    keys: { bind: ["", 21.5] },
    fields: [
      text("unit", "Unit"),
      number("precision", "Decimals"),
      text("caption", "Line under it"),
    ],
  },
  gauge: {
    name: "Gauge",
    ui: "gauge",
    group: "show",
    span: [1, 1],
    node: { label: "Gauge", icon: "drop", unit: "%" },
    keys: { bind: ["", 50] },
    fields: [text("unit", "Unit"), number("min", "From", 0), number("max", "To", 100)],
  },
  state: {
    name: "State",
    ui: "tag",
    group: "show",
    span: [1, 1],
    node: { label: "State", icon: "info" },
    keys: { bind: ["", "home"] },
    fields: [],
  },
  chart: {
    name: "Chart",
    ui: "chart-line",
    group: "show",
    span: [2, 1],
    node: { label: "Chart", icon: "chart-line" },
    keys: { bind: ["", 6], history: ["_history", [3, 4, 3, 5, 6, 5, 7, 6]] },
    fields: [text("unit", "Unit")],
  },
  // A graph of one or more series, each from its own entity. Not a tile wired
  // by one entity: its series are picked in the inspector, so it is never
  // offered as another way to show a tile ("alone").
  graph: {
    name: "Graph",
    ui: "chart-line-up",
    group: "show",
    span: [2, 1],
    node: { series: [{ kind: "area" }], axes: true },
    entity: false,
    alone: true,
    fields: [],
  },
  weather: {
    name: "Weather",
    ui: "cloud-sun",
    group: "show",
    span: [2, 1],
    node: { label: "Outside", icon: "sun-horizon", unit: "°" },
    keys: {
      bind: ["", 12],
      condition: ["_condition", "partlycloudy"],
      forecast: [
        "_forecast",
        [
          { day: "Thu", condition: "sunny", high: 14 },
          { day: "Fri", condition: "rainy", high: 11 },
          { day: "Sat", condition: "cloudy", high: 12 },
        ],
      ],
    },
    fields: [text("unit", "Unit"), flag("sky", "Draw the weather behind it, moving", false)],
  },
  clock: {
    name: "Clock",
    ui: "clock",
    group: "show",
    span: [2, 1],
    node: { label: "Home", icon: "house" },
    entity: false,
    fields: [
      choice("hours", "Hours", [
        ["24", "24 hours"],
        ["12", "12 hours"],
      ]),
    ],
  },
  list: {
    name: "List",
    ui: "list-bullets",
    group: "show",
    span: [2, 1],
    node: { label: "List", icon: "list-checks" },
    keys: { bind: ["", ["First thing", "Second thing"]] },
    fields: [number("max", "Rows", 4)],
  },
  print: {
    name: "Printer",
    ui: "cube",
    group: "show",
    span: [2, 1],
    node: { label: "Printer", icon: "package" },
    keys: {
      bind: ["", 42],
      state: ["_state", "printing"],
      remaining: ["_left", 84],
      layer: ["_layer", 112],
      layers: ["_layers", 240],
      nozzle: ["_nozzle", 220],
      bed: ["_bed", 60],
      title: ["_title", "bracket_v3.3mf"],
    },
    fields: [],
  },
  image: {
    name: "Picture",
    ui: "image",
    group: "show",
    span: [2, 2],
    node: { label: "Picture", icon: "camera" },
    keys: { bind: ["", null] },
    fields: [flag("frame", "In a card", true)],
  },
  text: {
    name: "Text",
    ui: "text-t",
    group: "show",
    span: [1, 1],
    node: { text: "Text", style: "title" },
    entity: false,
    plain: true,
    fields: [
      text("text", "Text"),
      choice("style", "Size", [
        ["caption", "Small"],
        ["body", "Normal"],
        ["strong", "Strong"],
        ["title", "Title"],
        ["number", "Large"],
        ["hero", "Largest"],
      ]),
      choice("align", "Sits", [
        ["left", "Left"],
        ["center", "Centre"],
        ["right", "Right"],
      ]),
    ],
  },
  toggle: {
    name: "Switch",
    ui: "toggle-right",
    group: "control",
    span: [1, 1],
    node: { label: "Switch", icon: "plug" },
    keys: { bind: ["", false] },
    fields: [text("on", "Says when on", "On"), text("off", "Says when off", "Off")],
  },
  light: {
    name: "Light",
    ui: "lightbulb",
    group: "control",
    span: [1, 1],
    node: { label: "Light", icon: "lightbulb" },
    keys: { bind: ["", true], level: ["_level", 60] },
    fields: [],
  },
  slider: {
    name: "Slider",
    ui: "sliders-horizontal",
    group: "control",
    span: [1, 1],
    node: { label: "Level", icon: "sliders", unit: "%" },
    keys: { bind: ["", 50] },
    fields: [
      text("unit", "Unit"),
      number("min", "From", 0),
      number("max", "To", 100),
      number("step", "Step", 1),
    ],
  },
  climate: {
    name: "Heating",
    ui: "thermometer",
    group: "control",
    span: [1, 1],
    node: { label: "Heating", icon: "fire", unit: "°" },
    keys: { bind: ["", 20.5], target: ["_target", 21] },
    fields: [
      text("unit", "Unit"),
      number("step", "Step", 0.5),
      number("min", "Lowest", 5),
      number("max", "Highest", 35),
    ],
  },
  media: {
    name: "Player",
    ui: "play-circle",
    group: "control",
    span: [2, 1],
    node: { label: "Player", icon: "music-notes" },
    keys: { bind: ["", "paused"], title: ["_title", "Nothing playing"], artist: ["_artist", ""] },
    fields: [],
  },
  actions: {
    name: "Keys",
    ui: "dots-three-circle",
    group: "control",
    span: [2, 1],
    node: { label: "Blind", icon: "garage" },
    keys: { bind: ["", "closed"] },
    fields: [],
  },
  chips: {
    name: "Choices",
    ui: "list-dashes",
    group: "control",
    span: [2, 1],
    node: { label: "Mode", icon: "sliders" },
    keys: { bind: ["", "Home"], options_bind: ["_options", ["Home", "Away", "Night"]] },
    fields: [],
  },
  button: {
    name: "Button",
    ui: "hand-tap",
    group: "control",
    span: [1, 1],
    node: { label: "Button", icon: "power" },
    fields: [],
  },
};

// The kind of component an entity becomes when added from Home Assistant.
const DOMAIN_TYPE = {
  light: "light",
  fan: "light",
  humidifier: "light",
  switch: "toggle",
  input_boolean: "toggle",
  siren: "toggle",
  lock: "state",
  cover: "actions",
  valve: "actions",
  vacuum: "actions",
  lawn_mower: "actions",
  alarm_control_panel: "state",
  timer: "actions",
  sensor: "value",
  counter: "value",
  binary_sensor: "state",
  person: "state",
  device_tracker: "state",
  sun: "state",
  update: "state",
  zone: "state",
  climate: "climate",
  water_heater: "climate",
  media_player: "media",
  weather: "weather",
  scene: "button",
  script: "button",
  button: "button",
  input_button: "button",
  automation: "button",
  number: "slider",
  input_number: "slider",
  select: "chips",
  input_select: "chips",
  todo: "list",
  calendar: "list",
  camera: "image",
  image: "image",
};
// A sensor that says a word is a state, not a number.
// A printer says what it is doing through a dozen sensors that share the start
// of their names. Picked by any one of them, the tile finds the rest.
const PRINT_PARTS = {
  bind: /(print_)?progress$|percent(age)?(_complete)?$/,
  state: /(print_)?status$|current_stage$|print_state$|current_state$/,
  remaining: /remaining_time$|time_remaining$|time_left$|print_time_left$/,
  layer: /current_layer$/,
  layers: /total_layer_count$|total_layers?$|layer_count$/,
  nozzle: /nozzle_temp(erature)?$|hotend(_actual)?(_temp(erature)?)?$|tool_?0?_temp(erature)?$/,
  bed: /bed_temp(erature)?$|bed(_actual)?$/,
  title: /task_name$|file_?name$|job_name$|gcode_file(_name)?$|print_file$/,
};
function printerParts(entity) {
  const own = entity.entity_id.split(".")[1];
  const hit = Object.values(PRINT_PARTS)
    .map((re) => own.match(re))
    .find(Boolean);
  if (!hit) return null;
  const stem = own.slice(0, hit.index);
  const found = {};
  for (const e of ha.entities) {
    const name = e.entity_id.split(".")[1];
    if (!name.startsWith(stem)) continue;
    const rest = name.slice(stem.length);
    if (e.domain === "sensor")
      for (const [slot, re] of Object.entries(PRINT_PARTS))
        if (!found[slot] && re.test(rest)) found[slot] = e;
    if ((e.domain === "image" || e.domain === "camera") && /cover|thumbnail|preview/.test(rest))
      found.art ??= e;
  }
  return found.bind ? found : null;
}
const typeFor = (e) =>
  (e.domain === "light" && e.on_off_only) || (e.domain === "fan" && !e.has_percentage)
    ? "toggle"
    : e.domain === "sensor" && /print/.test(e.entity_id) && printerParts(e)
      ? "print"
      : e.domain === "sensor" && !e.unit && Number.isNaN(Number(e.state))
        ? "state"
        : (DOMAIN_TYPE[e.domain] ?? "state");

// The least room a tile needs to say what it has to: a forecast and a player
// do not fit one column. Kept to what the page's grid has.
const LEAST = { weather: [2, 1], media: [2, 1], print: [2, 1] };
const leastOf = (type, g) => {
  const [c, r] = LEAST[type] ?? [1, 1];
  return [Math.min(c, g?.cols ?? c), Math.min(r, g?.rows ?? r)];
};

// The kinds of entity a component is made for: they lead the picker when it is
// opened from that component. Any entity can still be chosen.
const ACCEPTS = {
  toggle: ["switch", "input_boolean", "light", "fan", "siren", "humidifier", "automation"],
  light: ["light", "fan", "humidifier"],
  value: ["sensor", "counter", "number", "input_number"],
  chart: ["sensor", "number", "input_number"],
  print: ["sensor"],
  gauge: ["sensor", "number", "input_number"],
  state: [
    "lock",
    "alarm_control_panel",
    "binary_sensor",
    "person",
    "device_tracker",
    "sun",
    "update",
    "sensor",
  ],
  slider: ["number", "input_number", "light", "fan", "cover", "humidifier"],
  climate: ["climate", "water_heater"],
  media: ["media_player"],
  weather: ["weather"],
  button: ["scene", "script", "button", "input_button", "automation"],
  actions: ["cover", "valve", "vacuum", "lawn_mower", "timer"],
  chips: ["select", "input_select", "climate", "fan"],
  image: ["camera", "image", "media_player", "person"],
  list: ["todo", "calendar"],
};

// Home Assistant's kinds as the picker names and draws them.
const DOMAINS = {
  light: ["Lights", "lightbulb"],
  switch: ["Switches", "toggle-right"],
  input_boolean: ["Toggles", "toggle-left"],
  sensor: ["Sensors", "gauge"],
  binary_sensor: ["On or off sensors", "radio-button"],
  climate: ["Climate", "thermometer"],
  water_heater: ["Water heaters", "drop-half"],
  media_player: ["Players", "speaker-high"],
  weather: ["Weather", "cloud-sun"],
  cover: ["Covers", "garage"],
  valve: ["Valves", "pipe"],
  fan: ["Fans", "fan"],
  humidifier: ["Humidifiers", "drop"],
  lock: ["Locks", "lock"],
  siren: ["Sirens", "megaphone"],
  scene: ["Scenes", "palette"],
  script: ["Scripts", "scroll"],
  automation: ["Automations", "robot"],
  button: ["Buttons", "hand-tap"],
  input_button: ["Button helpers", "hand-tap"],
  person: ["People", "user"],
  device_tracker: ["Trackers", "map-pin"],
  zone: ["Zones", "map-trifold"],
  camera: ["Cameras", "camera"],
  image: ["Images", "image"],
  vacuum: ["Vacuums", "broom"],
  lawn_mower: ["Mowers", "leaf"],
  alarm_control_panel: ["Alarms", "shield-check"],
  todo: ["To-do lists", "list-checks"],
  calendar: ["Calendars", "calendar"],
  select: ["Selects", "list-dashes"],
  input_select: ["Dropdowns", "list-dashes"],
  number: ["Numbers", "sliders-horizontal"],
  input_number: ["Number helpers", "sliders-horizontal"],
  counter: ["Counters", "plus-circle"],
  timer: ["Timers", "timer"],
  sun: ["Sun", "sun"],
  update: ["Updates", "package"],
};
const domainName = (d) =>
  DOMAINS[d]?.[0] ?? d.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());
const domainIcon = (d) => DOMAINS[d]?.[1] ?? "circle-dashed";

// The keys a card of keys gets for a kind of entity: an icon and the service it calls.
const KEYSETS = {
  cover: [
    "garage",
    ["arrow-up", "open_cover"],
    ["pause", "stop_cover"],
    ["arrow-down", "close_cover"],
  ],
  valve: ["drop", ["arrow-up", "open_valve"], ["arrow-down", "close_valve"]],
  vacuum: ["robot", ["play", "start"], ["pause", "pause"], ["house", "return_to_base"]],
  lawn_mower: ["leaf", ["play", "start_mowing"], ["pause", "pause"], ["house", "dock"]],
  timer: ["timer", ["play", "start"], ["pause", "pause"], ["x", "cancel"]],
};
// The icon a reading or a state gets from what Home Assistant says it is of.
const CLASS_ICON = {
  temperature: "thermometer",
  humidity: "drop",
  moisture: "drop",
  battery: "battery-full",
  power: "lightning",
  energy: "lightning",
  illuminance: "sun",
  carbon_dioxide: "leaf",
  door: "door",
  window: "door",
  garage_door: "garage",
  lock: "lock",
  motion: "user",
  occupancy: "users",
  presence: "users",
  smoke: "fire",
  plug: "plug",
  connectivity: "wifi-high",
  wind_speed: "wind",
};
const DOMAIN_ICON = { person: "user", device_tracker: "map-pin", sun: "sun", update: "package" };

let tn = null,
  image = null,
  kind = Number(root.dataset.glassKind);
let doc = null,
  page = 0,
  sel = -1,
  tryIt = false,
  drag = null,
  ghost = null;
let ha = { configured: false, entities: [] };
const history = [],
  future = [];
// A node anywhere on the page, by its path of child indexes from the page's
// root ([2, 0]: the root's third child's first). `sel` stays the index of a
// component on a grid page; `deep` is for everything else: what is inside a
// card, and anything on a page that is drawn freely.
let deep = null,
  freeDrag = null;
// Simple keeps to tiles and plain choices. Expert adds drawing a page freely,
// places in pixels, value keys and the scene as JSON. Whatever is only for an
// expert carries data-expert, and the style sheet keeps it out of sight.
const MODE_KEY = "tesserae.native.mode";
let expert = false;
try {
  expert = localStorage.getItem(MODE_KEY) === "expert";
} catch {
  /* private mode */
}
const ex = (node) => {
  node.dataset.expert = "";
  return node;
};

// ---- the renderer ----------------------------------------------------------

const withString = (s, fn) => {
  const p = tn.stringToNewUTF8(s);
  try {
    return fn(p);
  } finally {
    tn._free(p);
  }
};
// The values last shown, kept so the small pictures of the other pages show them too.
const shown = new Map();
// What the renderer was last told for each key, as text: a value that has not
// changed is not told again, so a page nothing happened on is not drawn again.
const told = new Map();
// Values the author has the preview take for a while, whatever the house says:
// "Show as if" in a part's Show when. The preview's only; nothing is sent.
const asIf = new Map();
const setPreview = (key, value) => {
  if (asIf.has(key)) value = asIf.get(key);
  const text = JSON.stringify(value);
  if (told.get(key) === text) return;
  told.set(key, text);
  wakePreview();
  shown.set(key, value);
  withString(key, (k) => withString(text, (v) => tn._tnw_set(k, v)));
};
// While a page is arranged a camera is a still. Played, each frame is the
// whole picture in raw pixels, fetched, copied and drawn several times a
// second, and the editor crawls. The document keeps "live"; only the preview
// goes without it, and Try it plays the camera as the screen would.
const stills = (key, value) => {
  if (value && value.type === "image" && value.live) {
    const still = { ...value };
    delete still.live;
    return still;
  }
  return value;
};
const forPreview = (scene) => JSON.stringify(scene, stills);
let mini = null,
  miniShot = null,
  thumbTimer = 0;
const inMini = (text, fn) => {
  const p = mini.stringToNewUTF8(text);
  try {
    return fn(p);
  } finally {
    mini._free(p);
  }
};
// Draw every page into its small canvas in the strip under the screen.
// The small picture last drawn of each page, by the page's id, with what it
// was drawn from. A page that has not changed keeps its picture: only the
// pages a change touched are drawn again.
const thumbs = new Map();
let thumbRound = 0; // goes up when a picture a small page waited for arrives
function paintThumb(c) {
  const kept = thumbs.get(doc.pages[Number(c.dataset.neThumb)]?.id);
  if (kept && kept.picture.width === c.width && kept.picture.height === c.height)
    c.getContext("2d").drawImage(kept.picture, 0, 0);
  return kept;
}
function drawThumbs() {
  if (!mini || !doc) return;
  const canvases = [...root.querySelectorAll("canvas[data-ne-thumb]")];
  if (!canvases.length) return;
  // Everything a page's picture is drawn from besides the page itself.
  const around = JSON.stringify([
    { ...doc, pages: undefined, rest: undefined, alerts: undefined },
    [...shown],
    kind,
    W,
    H,
    thumbRound,
  ]);
  const from = (c) => around + JSON.stringify(doc.pages[Number(c.dataset.neThumb)]);
  const stale = canvases.filter((c) => paintThumb(c)?.from !== from(c));
  if (!stale.length) return;
  if (!loadMini(doc)) return;
  for (const c of stale) {
    drawMini(Number(c.dataset.neThumb));
    const to = c.getContext("2d");
    to.imageSmoothingQuality = "high";
    to.drawImage(miniShot, 0, 0, c.width, c.height);
    const picture = document.createElement("canvas");
    picture.width = c.width;
    picture.height = c.height;
    picture.getContext("2d").drawImage(c, 0, 0);
    thumbs.set(doc.pages[Number(c.dataset.neThumb)]?.id, { from: from(c), picture });
  }
}
function loadMini(scene) {
  if (
    !inMini(forPreview({ ...scene, rest: undefined, alerts: undefined }), (p) => mini._tnw_load(p))
  )
    return false;
  for (const [key, value] of shown)
    inMini(key, (k) => inMini(JSON.stringify(value), (v) => mini._tnw_set(k, v)));
  return true;
}
function drawMini(index) {
  const shot = miniShot.getContext("2d"),
    pixels = shot.createImageData(W, H);
  mini._tnw_show_page(index);
  for (let i = 0; i < 14; i++) mini._tnw_step(100); // past the page's way of coming in
  while (mini._tnw_take_action());
  let given = false;
  for (let asked; (asked = mini._tnw_take_image_request());) {
    const [key, w, h] = mini.UTF8ToString(asked).split("\n");
    given = miniPicture(key, Number(w), Number(h)) || given;
  }
  if (given) for (let i = 0; i < 3; i++) mini._tnw_step(100);
  const at = mini._tnw_pixels();
  pixels.data.set(mini.HEAPU8.subarray(at, at + pixels.data.length));
  shot.putImageData(pixels, 0, 0);
}
// A picture for the small renderer: handed over at once when it is already
// here, else fetched, and the strip drawn again when it arrives.
function miniPicture(key, w, h) {
  const source = doc.sources?.[key];
  if (!source?.picture) return false;
  const name = JSON.stringify([source, w, h, kind]);
  let got = pictures.get(name);
  if (!got) {
    got = {
      at: Date.now(),
      bytes: fetch(urls.picture, {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ source, w, h, inks: INKS[kind] }),
      })
        .then((r) => (r.ok ? r.arrayBuffer() : null))
        .catch(() => null),
    };
    pictures.set(name, got);
  }
  if (!got.ready) {
    if (!got.waited) {
      got.waited = true;
      got.bytes.then((buffer) => {
        got.ready = buffer ? new Uint8Array(buffer) : null;
        if (got.ready) {
          thumbRound++;
          thumbsSoon();
        }
      });
    }
    return false;
  }
  if (got.ready.length !== w * h * mini._tnw_image_bpp()) return false;
  const p = mini._malloc(got.ready.length);
  mini.HEAPU8.set(got.ready, p);
  inMini(key, (k) => mini._tnw_set_image(k, w, h, p));
  mini._free(p);
  return true;
}
function thumbsSoon() {
  clearTimeout(thumbTimer);
  thumbTimer = setTimeout(drawThumbs, 350);
}

let glassRequest = 0;
async function makeGlass() {
  const request = ++glassRequest;
  const [fresh, small] = await Promise.all([createTn(), createTn()]);
  if (request !== glassRequest) return false;
  const {
    size: [width, height],
  } = previewSize();
  const select = $("glass");
  const mode = Number(select.selectedOptions[0]?.dataset.kind ?? select.value);
  if (!fresh._tnw_create(width, height, mode)) throw new Error("the preview could not start");
  [W, H, kind] = [width, height, mode];
  tn = fresh;
  mini = small._tnw_create(W, H, kind) ? small : null;
  select.title = select.selectedOptions[0]?.textContent ?? "";
  canvas.width = W;
  canvas.height = H;
  $("glassbox").dataset.upright = W < H ? "1" : "0";
  // The glass is drawn as large as its place allows, at its own shape.
  $("glassbox").style.setProperty("--ne-ratio", String(W / H));
  pictures.clear();
  told.clear();
  thumbs.clear();
  image = ctx.createImageData(W, H);
  $("dims").textContent = `${W}×${H}`;
  // A second renderer draws the pictures of the pages that are not being worked on.
  miniShot = document.createElement("canvas");
  miniShot.width = W;
  miniShot.height = H;
  canvas.dataset.paper = kind === 0 ? "0" : "1";
  $("theme-wrap").hidden = kind !== 0;
  $("accent-wrap").hidden = (kind !== 0 && kind !== 3 && kind !== 4) || !doc?.theme_id;
  drawPlay();
  return true;
}

// A picture the renderer asks for: fetched in the glass's own pixels, of the
// source the document gives its key, saved or not. Kept a short while, since
// every change to the document builds the page again and asks again.
const pictures = new Map();
// Six-colour paper (kind 3) is drawn in colour like a lit glass, so its pictures come the same way.
const INKS = [0, 4, 2, 6, 16];
// How long a picture is kept: every change to the document builds the page
// again and asks again, and a camera being arranged is a still (see `stills`).
const PICTURE_KEPT_MS = 60000;
// Is the picture under this key played somewhere in the document? While the
// page is tried such a picture is not kept: the renderer asks for the next
// one only when the last has come, and each ask is for a new one.
function shownLive(key) {
  let found = false;
  (function walk(node) {
    if (found || !node || typeof node !== "object") return;
    if (node.type === "image" && node.bind === key && node.live) found = true;
    else for (const inner of Object.values(node)) walk(inner);
  })(doc.pages);
  return found;
}
async function loadPicture(glass, key, w, h) {
  const source = doc.sources?.[key];
  if (!source?.picture) return;
  const name = JSON.stringify([source, w, h, kind]);
  let got = pictures.get(name);
  const keep = tryIt && shownLive(key) ? 100 : PICTURE_KEPT_MS;
  if (!got || Date.now() - got.at > keep) {
    got = {
      at: Date.now(),
      bytes: fetch(urls.picture, {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ source, w, h, inks: INKS[kind] }),
      })
        .then((r) => (r.ok ? r.arrayBuffer() : null))
        .catch(() => null),
    };
    pictures.set(name, got);
  }
  const buffer = await got.bytes;
  if (!buffer) return pictures.delete(name);
  const bytes = new Uint8Array(buffer);
  if (glass !== tn || bytes.length !== w * h * tn._tnw_image_bpp()) return;
  const p = tn._malloc(bytes.length);
  tn.HEAPU8.set(bytes, p);
  withString(key, (k) => tn._tnw_set_image(k, w, h, p));
  tn._free(p);
  wakePreview();
}

function rect(index) {
  const p = tn._tnw_rect(index);
  if (!p) return null;
  const [x, y, w, h] = tn.HEAP32.subarray(p >> 2, (p >> 2) + 4);
  return { x, y, w, h };
}

// ---- the model -------------------------------------------------------------

const grid = () => {
  const r = doc.pages[page]?.root;
  return r && r.type === "grid" ? r : null;
};
const kids = () => grid()?.children ?? [];
const newId = () => "n" + Math.random().toString(36).slice(2, 7);
const fits = (c, r, cs, rs, skip) => fitsGrid(grid(), [c, r], [cs, rs], skip);
const firstFree = (cs, rs, skip) => vacancy(grid(), [cs, rs], skip);

function placeTiles(g, positions) {
  if (positions)
    g.children.forEach((n, i) => {
      n.at = positions[i];
    });
}

// Keep older layouts manual by default. This is an editing preference, not
// a device setting, so changing it never marks a panel as edited.
let flowPreference;
const autoArrange = () => flowPreference ?? doc.look === "studio";
$("flow").onchange = () => {
  flowPreference = $("flow").checked;
};
$("pack").onclick = () => {
  const g = grid(),
    positions = arrangeGrid(g);
  if (!positions) return status("These tiles can't be packed at their current sizes.");
  if (positions.every(([x, y], i) => x === g.children[i].at[0] && y === g.children[i].at[1]))
    return status("The tiles already fit together.");
  change(() => placeTiles(g, positions));
  status("Filled the gaps.");
};
$("spacing").onchange = () => {
  const gap = Number($("spacing").value);
  change(() => {
    grid().gap = gap;
  });
};

function blankPage() {
  const [cols, rows] = previewSize().grid;
  return { id: "page" + newId(), root: { type: "grid", cols, rows, children: [] } };
}

// Every node of a grid page gets the cells the renderer would give it, written down.
function normalise() {
  doc.scene ??= 0;
  doc.data ??= {};
  doc.sources ??= {};
  doc.actions ??= {};
  if (!Array.isArray(doc.pages) || !doc.pages.length) {
    doc.pages = [blankPage()];
    doc.touches ??= "auto"; // a page begun here has its holds worked out
  }
  const was = page;
  doc.pages.forEach((p, i) => {
    if (p.root?.type !== "grid") return;
    page = i;
    p.root.cols = Math.max(1, Math.min(12, p.root.cols || 2));
    p.root.rows = Math.max(1, Math.min(12, p.root.rows || 2));
    p.root.children ??= [];
    p.root.children.forEach((n, index) => {
      if (n.at) return;
      const [cs, rs] = spanOf(n);
      const at = firstFree(Math.min(cs, p.root.cols), Math.min(rs, p.root.rows), index);
      if (at) n.at = at;
    });
  });
  page = Math.min(was, doc.pages.length - 1);
}

const owns = (id, key) => key === id || key.startsWith(id + "_") || key.startsWith(id + ".");
const tileSuffixes = new Set([
  "",
  "_art",
  "_color",
  "_live",
  ...Object.values(TYPES).flatMap((t) => Object.values(t.keys ?? {}).map(([suffix]) => suffix)),
]);
function forget(id, parts = ["data", "sources", "actions"]) {
  for (const part of parts)
    for (const k of Object.keys(doc[part])) {
      if (!owns(id, k)) continue;
      // Only generated key names belong to this tile. Expert scenes can
      // contain independent siblings like lamp and lamp_other.
      const suffix = k.slice(id.length);
      if (
        suffix.startsWith("_nw_") ||
        owns(id + "_more", k) ||
        (part === "actions"
          ? /^\.(tap|set|level|next|previous|pick|tick|k\d+)$/.test(suffix)
          : tileSuffixes.has(suffix))
      )
        delete doc[part][k];
    }
  // The page its hold opened was the server's making for this node: it goes too.
  if (parts.includes("data")) dropSheet(id);
}

// ---- touches ------------------------------------------------------------------
//
// What a hold does is worked out by the server (app/native_kit.py): with
// "touches": "auto" on the document, a tile that names its entity is given a
// page of that entity's controls, called "<id>_more". The editor asks for the
// document with those pages put in after each change, and for what every touch
// does in words, which it lists beside the page.
const isSheet = (p) => typeof p?.id === "string" && p.id.endsWith("_more");
function dropSheet(id) {
  const at = doc.pages.findIndex((p) => p.id === id + "_more");
  if (at < 0) return;
  doc.pages.splice(at, 1);
  for (const part of ["data", "sources", "actions"])
    for (const key of Object.keys(doc[part])) if (owns(id + "_more", key)) delete doc[part][key];
  if (page >= at && page > 0) page--;
}

let touches = [],
  touchTimer = 0;
function mapSoon() {
  clearTimeout(touchTimer);
  touchTimer = setTimeout(mapTouches, 250);
}
async function mapTouches() {
  const sent = JSON.stringify(doc);
  let got;
  try {
    got = await (
      await fetch(urls.touches, {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: sent,
      })
    ).json();
  } catch {
    return;
  }
  if (!got?.ok) return;
  // Changed while the answer was on its way: this one is for a page that is gone.
  if (JSON.stringify(doc) !== sent) return mapSoon();
  touches = got.touches ?? [];
  if (JSON.stringify(got.scene) !== sent) {
    const here = doc.pages[page]?.id,
      wasSaved = sent === savedText;
    doc = got.scene;
    normalise();
    page = Math.max(
      0,
      doc.pages.findIndex((p) => p.id === here)
    );
    // A page that was as saved still is: the server would have made the same of it.
    if (wasSaved) savedText = JSON.stringify(doc);
    return refresh();
  }
  drawInspector();
}

// What a hold on a tile does, to choose: worked out, nothing, or a page of the scene's own.
function holdField(node) {
  const auto = doc.touches === "auto" && node.entity;
  const pages = doc.pages.filter((p) => p.detail && !isSheet(p));
  const select = el(
    "select",
    {
      onchange: (e) =>
        change(() => {
          const v = e.target.value;
          if (node.id) dropSheet(node.id);
          delete node.hold_auto;
          if (v === "=auto") delete node.hold;
          else if (v === "=none") {
            if (auto) node.hold = false;
            else delete node.hold;
          } else node.hold = { opens: v, mark: true };
        }),
    },
    ...(auto
      ? [el("option", { value: "=auto", textContent: "Its own controls (automatic)" })]
      : []),
    el("option", { value: "=none", textContent: "Nothing" }),
    ...pages.map((p) => el("option", { value: p.id, textContent: `Opens ${pageName(p)}` }))
  );
  const mine =
    node.hold && typeof node.hold === "object" && !node.hold_auto ? node.hold.opens : null;
  select.value = mine ?? (auto && node.hold !== false ? "=auto" : "=none");
  const row = touches.find((t) => t.id && t.id === node.id);
  const says = el("small", {
    className: "ne-touch-says",
    textContent:
      select.value === "=auto" ? (row?.hold ? `${row.hold}.` : "Waiting for device details.") : "",
  });
  const parts = [field("A hold", select), says];
  if (node.hold_auto && node.hold?.opens)
    parts.push(
      el("button", {
        type: "button",
        className: "btn",
        textContent: "Preview device controls",
        onclick: () => {
          const at = doc.pages.findIndex((p) => p.id === node.hold.opens);
          if (at < 0) return;
          if (!tryIt) $("try").click();
          tn._tnw_show_page(at);
          wakePreview();
          canvas.focus();
        },
      })
    );
  return parts;
}

// The page's touches in words, and the switch that has the holds worked out.
function touchParts() {
  const here = doc.pages[page];
  const rows = touches.filter((t) => t.page === here.id);
  const line = (what, says) =>
    says ? el("div", {}, el("b", { textContent: what }), " ", says) : null;
  const list = el(
    "div",
    { className: "ne-touches" },
    ...rows.map((t) =>
      el(
        "div",
        { className: "ne-touch" },
        el("strong", { textContent: t.name }),
        ...[line("Tap", t.tap), line("Hold", t.hold)].filter(Boolean)
      )
    )
  );
  return [
    el("hr"),
    el("h2", { textContent: "Touches" }),
    el(
      "label",
      {
        className: "ne-check",
        title:
          "A tile from Home Assistant opens a page of its own controls when a finger stays on it: a lamp's brightness and colour, a blind's position, a thermostat's modes.",
      },
      el("input", {
        type: "checkbox",
        checked: doc.touches === "auto",
        onchange: (e) =>
          change(() => {
            if (e.target.checked) doc.touches = "auto";
            else {
              delete doc.touches;
              // The pages that were worked out go, and the holds that opened them.
              for (const p of doc.pages)
                for (const n of p.root?.children ?? [])
                  if (n.hold_auto) {
                    if (n.id) dropSheet(n.id);
                    for (const part of ["data", "sources", "actions"])
                      for (const k of Object.keys(doc[part]))
                        if (n.id && owns(n.id + "_more", k)) delete doc[part][k];
                    delete n.hold;
                    delete n.hold_auto;
                  }
            }
          }),
      }),
      " A hold opens a tile's own controls"
    ),
    rows.length
      ? list
      : el("p", {
          className: "ne-empty",
          textContent: "Nothing on this page answers a touch yet.",
        }),
  ];
}

// How much, for the kinds that have a level: the attribute it is read from,
// the service that sets it and under which name, and what full is.
function accepts(type, entity) {
  const d = entity.domain;
  if (type === "state") return ACCEPTS.state.includes(d) || !DOMAIN_TYPE[d];
  if (!ACCEPTS[type]?.includes(d)) return false;
  if (type === "slider") {
    if (d === "light") return entity.dimmable;
    if (d === "fan") return entity.has_percentage;
    if (d === "cover") return entity.has_position;
  }
  if (type === "chips" && d === "fan") return entity.has_presets;
  if (d === "sensor" && ["value", "chart", "gauge"].includes(type))
    return Boolean(entity.unit) || Number.isFinite(Number(entity.state));
  return true;
}

const LEVELS = {
  light: ["brightness", "light.turn_on", "brightness_pct", 255],
  fan: ["percentage", "fan.set_percentage", "percentage", 0],
  cover: ["current_position", "cover.set_cover_position", "position", 0],
  humidifier: ["humidity", "humidifier.set_humidity", "humidity", 0],
};
// Give a node its keys, and say where its values come from and what a tap does:
// a Home Assistant entity, or values the server holds itself.
function wire(node, entity, model = doc) {
  if (node.entity !== entity?.entity_id) delete node.related;
  const T = TYPES[node.type],
    id = node.id;
  const old = ha.entities.find((e) => e.entity_id === node.entity);
  const autoLabel =
    !node.label ||
    node.label === T.node.label ||
    node.label === old?.name ||
    node.label === node.entity;
  const rule = node.while === liveKey(node) ? model.sources[node.while] : null;
  if (node.hold_auto) {
    if (model === doc) dropSheet(id);
    delete node.hold;
    delete node.hold_auto;
  }
  if (node.entity) {
    if (autoLabel) node.label = T.node.label;
    if (
      [
        "lock",
        "shield-check",
        "fan",
        "drop",
        CLASS_ICON[old?.device_class],
        DOMAIN_ICON[old?.domain],
      ].includes(node.icon)
    )
      node.icon = T.node.icon;
    if (
      (node.on === "Locked" && node.off === "Unlocked") ||
      (node.on === "Open" && node.off === "Closed")
    ) {
      delete node.on;
      delete node.off;
    }
    if (node.unit === old?.unit || node.type === "slider") {
      if (T.node.unit) node.unit = T.node.unit;
      else delete node.unit;
    }
    if (["slider", "climate", "light"].includes(node.type))
      for (const prop of ["min", "max", "step"]) delete node[prop];
  }
  if (model === doc) forget(id, ["sources", "actions"]);
  if (rule) {
    if (entity) model.sources[node.while] = { ...rule, ha: entity.entity_id };
    else delete node.while;
  }
  if (node.accent === "@" + id + "_color") {
    if (entity?.domain === "light")
      model.sources[id + "_color"] = { ha: entity.entity_id, attribute: "rgb_color", as: "color" };
    else delete node.accent;
  }
  for (const [prop, [suffix, held]] of Object.entries(T.keys ?? {})) {
    node[prop] = id + suffix;
    if (!(node[prop] in model.data)) model.data[node[prop]] = held;
  }
  for (const prop of [
    "action",
    "action_next",
    "action_previous",
    "action_level",
    "entity",
    "art",
    "widget",
  ])
    delete node[prop];
  const eid = entity?.entity_id,
    d = entity?.domain;
  const act = (name, spec) => {
    model.actions[`${id}.${name}`] = spec;
    return `${id}.${name}`;
  };
  const src = (suffix, spec) => {
    model.sources[id + suffix] = { ha: eid, ...spec };
  };
  const levelSource = (suffix, level) =>
    src(suffix, { attribute: level[0], ...(level[3] ? { percent_of: level[3] } : {}) });
  if (entity) {
    node.entity = eid;
    if (autoLabel) node.label = entity.name;
    const bounds =
      d === "climate" || d === "water_heater"
        ? ["min_temp", "max_temp", "target_temp_step"]
        : d === "humidifier"
          ? ["min_humidity", "max_humidity"]
          : ["min", "max", "step"];
    if (["slider", "climate", "light"].includes(node.type)) {
      bounds.forEach((attr, index) => {
        if (Number.isFinite(entity[attr])) node[["min", "max", "step"][index]] = entity[attr];
      });
    }
    const icon = CLASS_ICON[entity.device_class] ?? DOMAIN_ICON[d];
    if (icon && node.icon === T.node.icon && ["value", "state", "gauge"].includes(node.type))
      node.icon = icon;
  }
  switch (node.type) {
    case "value":
    case "gauge":
      if (entity) {
        src("", {});
        if (entity.unit) node.unit = entity.unit;
      }
      break;
    case "state":
      if (entity) {
        const sensitive = d === "lock" || d === "alarm_control_panel";
        src("", sensitive ? { lock_status: true } : {});
        if (sensitive) {
          model.data[id] = "unavailable";
          node.icon = d === "lock" ? "lock" : "shield-check";
        }
      }
      break;
    case "chart":
      if (entity) {
        src("", {});
        model.sources[id + "_history"] = { history: eid, hours: 24, points: 48 };
        if (entity.unit) node.unit = entity.unit;
      }
      break;
    case "toggle":
      if (node.icon === T.node.icon || node.icon === "lightbulb" || node.icon === "fan") {
        node.icon = d === "light" ? "lightbulb" : d === "fan" ? "fan" : T.node.icon;
      }
      if (!entity) {
        node.action = act("tap", { set: id });
        break;
      }
      if (d === "cover") {
        src("", { on_state: "open" });
        node.on = "Open";
        node.off = "Closed";
        node.action = act("tap", {
          ha: "cover.toggle",
          on: "cover.open_cover",
          off: "cover.close_cover",
          entity_id: eid,
        });
      } else {
        src("", {});
        node.action = act("tap", {
          ha: `${d}.toggle`,
          on: `${d}.turn_on`,
          off: `${d}.turn_off`,
          entity_id: eid,
        });
      }
      break;
    case "light": {
      if (!entity) {
        node.action = act("tap", { set: id });
        node.action_level = act("level", { set: id + "_level" });
        break;
      }
      const level = accepts("slider", entity) ? LEVELS[d] : null;
      src("", {});
      node.action = act("tap", {
        ha: `${d}.toggle`,
        on: `${d}.turn_on`,
        off: `${d}.turn_off`,
        entity_id: eid,
      });
      if (d === "fan") node.icon = "fan";
      if (d === "humidifier") node.icon = "drop";
      if (level) {
        levelSource("_level", level);
        node.action_level = act("level", { ha: level[1], entity_id: eid, value_key: level[2] });
      } else {
        // Nothing to say how much of: a switch that fills, without the bar.
        delete node.level;
        delete model.data[id + "_level"];
      }
      break;
    }
    case "slider": {
      const level = LEVELS[d];
      if (!entity) node.action = act("set", { set: id });
      else if (level) {
        levelSource("", level);
        node.max ??= 100;
        node.unit = "%";
        node.action = act("set", { ha: level[1], entity_id: eid, value_key: level[2] });
      } else {
        src("", {});
        node.unit = entity.unit ?? "";
        node.action = act("set", { ha: `${d}.set_value`, entity_id: eid, value_key: "value" });
      }
      break;
    }
    case "climate":
      if (!entity) {
        node.action = act("set", { set: id + "_target" });
        break;
      }
      src("", { attribute: "current_temperature" });
      src("_target", { attribute: "temperature" });
      node.action = act("set", {
        ha: `${d === "water_heater" ? d : "climate"}.set_temperature`,
        entity_id: eid,
        value_key: "temperature",
      });
      break;
    case "media":
      if (!entity) break;
      src("", {});
      src("_title", { attribute: "media_title" });
      src("_artist", { attribute: "media_artist" });
      // The cover is a picture: its word changes with the track.
      node.art = id + "_art";
      model.sources[id + "_art"] = { picture: { ha: eid } };
      node.action = act("tap", { ha: "media_player.media_play_pause", entity_id: eid });
      node.action_next = act("next", { ha: "media_player.media_next_track", entity_id: eid });
      node.action_previous = act("previous", {
        ha: "media_player.media_previous_track",
        entity_id: eid,
      });
      break;
    case "weather":
      if (entity) {
        src("", { attribute: "temperature" });
        src("_condition", {});
        model.sources[id + "_forecast"] = { forecast: eid };
      }
      break;
    case "actions": {
      const set = KEYSETS[d];
      if (entity) src("", {});
      if (set) {
        node.icon = set[0];
        node.keys = set.slice(1).map(([icon, service], i) => ({
          icon,
          action: act("k" + i, { ha: `${d}.${service}`, entity_id: eid }),
        }));
      } else if (entity) {
        node.keys = [
          { icon: "power", action: act("k0", { ha: "homeassistant.toggle", entity_id: eid }) },
        ];
      } else {
        node.keys = [
          ["arrow-up", "open"],
          ["pause", "stopped"],
          ["arrow-down", "closed"],
        ].map(([icon, to], i) => ({ icon, action: act("k" + i, { set: id, to }) }));
      }
      break;
    }
    case "chips": {
      if (!entity) {
        node.action = act("pick", { set: id });
        break;
      }
      const [options, service, name, attribute] =
        d === "climate"
          ? ["hvac_modes", "climate.set_hvac_mode", "hvac_mode"]
          : d === "fan"
            ? ["preset_modes", "fan.set_preset_mode", "preset_mode", "preset_mode"]
            : ["options", `${d}.select_option`, "option"];
      src("", attribute ? { attribute } : {});
      src("_options", { attribute: options });
      node.action = act("pick", { ha: service, entity_id: eid, value_key: name });
      break;
    }
    case "list":
      if (!entity) break;
      if (d === "todo") {
        model.sources[id] = { todo: eid };
        node.action = act("tick", { todo: eid });
        node.icon = "list-checks";
      } else if (d === "calendar") {
        model.sources[id] = { calendar: eid, days: 2 };
        node.icon = "calendar";
      } else src("", {});
      break;
    case "print": {
      if (!entity) break;
      // One of the printer's sensors was picked: the others are found by name.
      const parts = printerParts(entity) ?? { bind: entity };
      for (const slot of Object.keys(T.keys)) {
        const from = parts[slot];
        const key = id + T.keys[slot][0];
        if (from) model.sources[key] = { ha: from.entity_id };
        else {
          delete node[slot]; // nothing to say of it: the card closes up
          delete model.data[key];
        }
      }
      if (parts.remaining?.unit === "h") node.remaining_in = "h";
      else delete node.remaining_in;
      if (parts.art) {
        node.art = id + "_art";
        model.sources[node.art] = { picture: { ha: parts.art.entity_id }, every: 120 };
      }
      if (node.label === T.node.label || node.label === entity.name)
        node.label = (entity.name || "Printer").replace(/\s*(print )?progress$/i, "") || "Printer";
      break;
    }
    case "image":
      if (entity)
        model.sources[id] =
          d === "camera" ? { picture: { ha: eid }, every: 30 } : { picture: { ha: eid } };
      break;
    case "button": {
      const service =
        {
          scene: "scene.turn_on",
          script: "script.turn_on",
          button: "button.press",
          input_button: "input_button.press",
          automation: "automation.trigger",
        }[d] ?? "homeassistant.toggle";
      node.action = act("tap", entity ? { ha: service, entity_id: eid } : { set: id });
      break;
    }
  }
}

// Offer conversion explicitly. An incompatible entity must never inherit the
// old service, and a cancelled replacement must leave the document untouched.
function bindEntity(node, entity) {
  const type = accepts(node.type, entity) ? node.type : typeFor(entity);
  const convert = type !== node.type;
  const previous = ha.entities.find((e) => e.entity_id === node.entity);
  const oldName = previous?.name ?? node.entity ?? node.label ?? TYPES[node.type].name;
  const spot = convert && node.at && grid() ? replacementSpot(node, entity) : null;
  if (spot && !spot.ok) return status("Make room for this control before replacing it.");
  const replacing = node.entity && node.entity !== entity.entity_id;
  if (
    (replacing || convert || node.widget) &&
    !window.confirm(
      "Replace " +
        oldName +
        " (" +
        TYPES[node.type].name +
        ") with " +
        entity.name +
        " (" +
        TYPES[type].name +
        ")?\n" +
        entity.entity_id +
        "\nThe tile’s generated values and actions will be replaced."
    )
  )
    return;
  const renamed =
    replacing && node.label && node.label !== oldName && node.label !== TYPES[node.type].node.label;
  const keepLabel =
    renamed &&
    window.confirm(
      "Keep the custom label “" + node.label + "”? Cancel to use “" + entity.name + "”."
    );
  change(() => {
    if (replacing && !keepLabel) node.label = entity.name;
    if (spot) {
      placeTiles(grid(), spot.reflow);
      node.at = spot.where;
      node.span = spot.span;
    }
    if (convert) become(node, type, entity);
    else wire(node, entity);
  });
}

// Drag preview, cell picker and insertion share the same footprint. Only
// an explicit quick-add without a target may search the rest of the page.
function replacementSpot(node, entity) {
  const type = accepts(node.type, entity) ? node.type : typeFor(entity);
  const span = spanOf(node).map((n, i) =>
    type === node.type ? n : Math.max(n, leastOf(type, grid())[i])
  );
  const plan = planSlot(grid(), node.at, span, kids().indexOf(node), autoArrange());
  return { type, ok: !!plan, ...plan };
}

function placement(type, at) {
  const g = grid();
  const preferred = TYPES[type].span.map((size, i) => Math.min(size, i ? g.rows : g.cols));
  for (const span of [preferred, leastOf(type, g)]) {
    const where = at ?? firstFree(...span);
    if (!where) continue;
    const plan = planSlot(g, where, span, -1, autoArrange());
    if (plan) return plan;
  }
  return null;
}

function addNode(type, at, entity = null, tweak = null) {
  const T = TYPES[type],
    g = grid();
  if ($("tabs").dataset.tab !== "home") showLeftTab("layers");
  if (!g) {
    // On a page drawn freely a component goes into the box picked, or the page's own.
    const into = deep && isFree(nodeAt(deep)) ? deep : [];
    const box = nodeAt(into);
    if (!isFree(box)) return status("Pick a box to put it in.");
    return change(() => {
      const node = { type, id: newId(), x: 24, y: 24, w: 240, h: 170, ...structuredClone(T.node) };
      wire(node, entity);
      tweak?.(node);
      box.children ??= [];
      box.children.push(node);
      sel = -1;
      deep = [...into, box.children.length - 1];
    });
  }
  const spot = placement(type, at);
  if (!spot)
    return status(
      at
        ? "That control will not fit here. Choose another space."
        : "No room on this page. Add a row or a column, or another page."
    );
  const { where, span } = spot;
  status("");
  change(() => {
    placeTiles(g, spot.reflow);
    const node = { type, id: newId(), at: where, span, ...structuredClone(T.node) };
    wire(node, entity);
    tweak?.(node);
    g.children.push(node);
    sel = g.children.length - 1;
  });
}

// The keys the series of every graph in a part read (the part, or what is in it).
function graphKeys(node) {
  const keys = [];
  const walk = (n) => {
    if (!n || typeof n !== "object") return;
    if (n.type === "graph") keys.push(...seriesOf(n).map((s) => s.history));
    (n.children ?? []).forEach(walk);
  };
  walk(node);
  return keys;
}

// Grid selections live on one page. The clipboard is local to this editor
// and snapshots generated bindings so rebinding the original cannot change it.
let selectedTiles = [],
  tileClipboard = null;
function selection() {
  if (deep || !kids()[sel]) return [];
  return selectedTiles.length && selectedTiles.includes(sel) ? selectedTiles : [sel];
}
function selectTiles(indices) {
  selectedTiles = indices;
  sel = indices.at(-1) ?? -1;
  deep = null;
  drawOverlay();
  drawInspector();
  drawTree();
}
function toggleTile(i) {
  const chosen = selection();
  selectTiles(chosen.includes(i) ? chosen.filter((j) => j !== i) : [...chosen, i]);
}
function copyTiles() {
  const tiles = selection().map((i) => kids()[i]);
  if (!tiles.length) return;
  const { sources, data, actions } = doc;
  tileClipboard = structuredClone({ tiles, sources, data, actions });
  status(tiles.length === 1 ? "Tile copied." : tiles.length + " tiles copied.");
  tileTools();
}
function insertCopies(tiles, source) {
  const draft = { ...grid(), children: [...kids()] };
  const positions = [];
  for (const tile of tiles) {
    const span = spanOf(tile),
      at = vacancy(draft, span);
    if (!at) return status("No space for a copy. Add a row or column in Screen settings.");
    draft.children.push({ at, span });
    positions.push(at);
  }
  change(() => {
    selectedTiles = tiles.map(
      (tile, i) => kids().push({ ...copyPart(tile, source), at: positions[i] }) - 1
    );
    sel = selectedTiles.at(-1);
  });
  status(tiles.length === 1 ? "Tile copied to page." : tiles.length + " tiles copied to page.");
}
function pasteTiles() {
  if (tileClipboard && grid() && !tryIt && !deep && !isSheet(doc.pages[page]))
    insertCopies(tileClipboard.tiles, tileClipboard);
}
function tileTools(point = null) {
  const bar = $("tile-tools"),
    count = selection().length;
  bar.hidden =
    tryIt || deep != null || !grid() || isSheet(doc.pages[page]) || (!count && !tileClipboard);
  bar.removeAttribute("style");
  bar.replaceChildren();
  if (bar.hidden) return;
  const action = (label, icon, fn) => {
    const button = el("button", { type: "button", title: label, onclick: fn }, phIcon(icon));
    button.setAttribute("aria-label", label);
    bar.append(button);
  };
  if (count) {
    if (count > 1) bar.append(el("span", { textContent: count + " selected" }));
    action("Copy selection", "copy", copyTiles);
    action("Duplicate selection", "copy-simple", duplicateSelection);
  }
  if (tileClipboard) action("Paste tiles", "clipboard-text", pasteTiles);
  if (count) action("Delete selection", "trash", removeSelected);
  if (point) {
    bar.style.position = "fixed";
    bar.style.left = Math.max(4, Math.min(point.clientX, innerWidth - bar.offsetWidth - 8)) + "px";
    bar.style.top = Math.max(4, Math.min(point.clientY, innerHeight - bar.offsetHeight - 8)) + "px";
    bar.querySelector("button").focus({ preventScroll: true });
  }
}
overlay.addEventListener("contextmenu", (e) => {
  if (!doc || !grid() || tryIt || isSheet(doc.pages[page])) return;
  const target = e.target.closest(".ne-node");
  if (!target && !tileClipboard) return;
  e.preventDefault();
  const i = Number(target?.dataset.index);
  if (!selection().includes(i)) selectTiles(target ? [i] : []);
  tileTools(e);
});
document.addEventListener("pointerdown", (e) => {
  const bar = $("tile-tools");
  if (bar.style.position && !bar.contains(e.target)) tileTools();
});
function removeSelected() {
  if (deep) {
    const path = deep;
    return change(() => {
      const [gone] = nodeAt(path.slice(0, -1)).children.splice(path[path.length - 1], 1);
      if (gone?.id) forget(gone.id);
      dropUnused(graphKeys(gone));
      sel = -1;
      deep = null;
    });
  }
  if (sel < 0) return;
  change(() => {
    for (const i of [...selection()].sort((a, b) => b - a)) {
      const [gone] = kids().splice(i, 1);
      if (gone.id) forget(gone.id);
      dropUnused(graphKeys(gone));
      for (const inside of gone.type === "stack" ? (gone.children ?? []) : [])
        if (inside.id) forget(inside.id);
      peeks.delete(gone.id);
    }
    if (autoArrange()) placeTiles(grid(), arrangeGrid(grid()));
    sel = -1;
    deep = null;
  });
}

// Copy editor-owned bindings under fresh keys. Literal labels, entity IDs and
// references to shared expert sources must survive even when they resemble IDs.
function copyPart(original, source = doc, replacementId = null) {
  const copy = structuredClone(original);
  const visit = (n) => {
    if (n.hold_auto) {
      delete n.hold;
      delete n.hold_auto; // mapTouches builds the copy's own detail page
    }
    if (n.id) {
      const from = n.id,
        id = n === copy && replacementId ? replacementId : newId();
      n.id = id;
      const prefix = from + "_nw_";
      const fields = Object.keys(source.sources).filter((k) => k.startsWith(prefix));
      if (fields.length) {
        for (const key of fields)
          doc.sources[id + key.slice(from.length)] = structuredClone(source.sources[key]);
        const rebind = (part) => {
          for (const [k, v] of Object.entries(part)) {
            if (typeof v === "string" && (v.startsWith(prefix) || v.startsWith("@" + prefix)))
              part[k] = v.replace(prefix, id + "_nw_");
            else if (v && typeof v === "object") rebind(v);
          }
        };
        rebind(n);
      }
      const renamed = (key) =>
        typeof key === "string" && owns(from, key) && tileSuffixes.has(key.slice(from.length))
          ? id + key.slice(from.length)
          : key;
      for (const suffix of tileSuffixes) {
        for (const section of ["sources", "data"])
          if (Object.hasOwn(source[section], from + suffix))
            doc[section][id + suffix] = structuredClone(source[section][from + suffix]);
      }
      for (const key of [...Object.keys(TYPES[n.type]?.keys ?? {}), "art", "while"])
        if (key in n) n[key] = renamed(n[key]);
      if (n.accent === "@" + from + "_color") n.accent = "@" + id + "_color";
      const action = (key) => {
        if (
          typeof key !== "string" ||
          !key.startsWith(from + ".") ||
          !Object.hasOwn(source.actions, key)
        )
          return key;
        const next = id + key.slice(from.length);
        const spec = structuredClone(source.actions[key]);
        if (spec?.set) spec.set = renamed(spec.set);
        doc.actions[next] = spec;
        return next;
      };
      for (const key of ["action", "action_level", "action_next", "action_previous"])
        if (key in n) n[key] = action(n[key]);
      if (Array.isArray(n.keys))
        for (const item of n.keys) if (item?.action) item.action = action(item.action);
    }
    for (const child of n.children ?? []) visit(child);
  };
  visit(copy);
  return copy;
}

function duplicateSelection() {
  if (tryIt || deep || isSheet(doc.pages[page])) return;
  const tile = kids()[sel],
    here = doc.pages[page];
  if (tile)
    return insertCopies(
      selection().map((i) => kids()[i]),
      doc
    );
  change(() => {
    const id = freshPageId("page" + newId());
    const copy = {
      ...structuredClone(here),
      id,
      title: pageName(here) + " copy",
      root: copyPart(here.root),
    };
    if (here.background && doc.sources[here.background]) {
      copy.background = "bg_" + id;
      doc.sources[copy.background] = structuredClone(doc.sources[here.background]);
    }
    openNewPage(copy);
  });
  status("Page duplicated.");
}
$("duplicate").onclick = duplicateSelection;

const snapshot = () => ({ scene: JSON.stringify(doc), page });
function change(fn) {
  history.push(snapshot());
  if (history.length > 100) history.shift();
  future.length = 0;
  const previousSelection = selectedTiles;
  fn();
  if (previousSelection === selectedTiles) selectedTiles = [];
  fixGrounds();
  refresh();
  mapSoon();
}

function stepBack(from, to) {
  const last = from.pop();
  if (!last) return;
  to.push(snapshot());
  doc = JSON.parse(last.scene);
  page = Math.min(last.page, doc.pages.length - 1);
  sel = -1;
  deep = null;
  reshape();
  mapSoon();
}
const undo = () => stepBack(history, future);
const redo = () => stepBack(future, history);

// Draw the document again, on a glass turned the way it now says.
async function reshape() {
  const [width, height] = previewSize().size;
  if (W !== width || H !== height) {
    if (!(await makeGlass())) return;
    refresh();
    return refreshValues();
  }
  refresh();
}

// Turn every grid page for the other orientation: columns and rows change
// places, and the components are laid out again in reading order at the sizes
// they had, on as many rows as that takes.
function turnPages() {
  const was = page;
  doc.pages.forEach((p, i) => {
    const g = p.root;
    if (g?.type !== "grid") return;
    page = i;
    [g.cols, g.rows] = [g.rows, g.cols];
    const order = [...(g.children ?? [])].sort(
      (a, b) => (a.at?.[1] ?? 99) - (b.at?.[1] ?? 99) || (a.at?.[0] ?? 99) - (b.at?.[0] ?? 99)
    );
    for (const n of order) delete n.at;
    for (const n of order) {
      const span = [Math.min(spanOf(n)[0], g.cols), spanOf(n)[1]];
      let at = firstFree(span[0], Math.min(span[1], g.rows));
      while (!at && g.rows < 12) {
        g.rows++;
        at = firstFree(span[0], Math.min(span[1], g.rows));
      }
      n.span = [span[0], Math.min(span[1], g.rows)];
      if (at) n.at = at;
    }
  });
  page = was;
}

// ---- drawing the editor ------------------------------------------------------

const el = (tag, props = {}, ...children) => {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
};
const phIcon = (name) => el("i", { className: `ph-bold ph-${name}` });
function status(message) {
  $("status").textContent = message;
}

// The scene as text, under Screen: written out only while it is open to be
// read. It is the whole document, and most changes are made with it shut.
function writeJson() {
  const text = $("json");
  if (text.closest("details").open && document.activeElement !== text)
    text.value = JSON.stringify(doc, null, 2);
}

let previousSources = {};
function refresh() {
  updateDirty();
  const sources = doc.sources ?? {};
  const sourceKeys = new Set([...Object.keys(previousSources), ...Object.keys(sources)]);
  let changed = false;
  for (const key of sourceKeys) {
    if (JSON.stringify(previousSources[key]) === JSON.stringify(sources[key])) continue;
    told.delete(key);
    shown.delete(key);
    asIf.delete(key);
    changed = true;
  }
  if (changed) {
    readings = {};
    previousSources = structuredClone(sources);
    clearTimeout(valueTimer);
    valueTimer = setTimeout(refreshValues, 100);
  }
  const ok = withString(rendered(), (p) => tn._tnw_load(p));
  wakePreview(); // a paused preview still settles what was built again
  lintSoon();
  $("error").textContent = ok ? "" : tn.UTF8ToString(tn._tnw_error());
  // The page built again is told what it was showing, whatever the load kept.
  if (ok)
    for (const [key, text] of told)
      withString(key, (k) => withString(text, (v) => tn._tnw_set(k, v)));
  if (ok && tn._tnw_page() !== page) {
    tn._tnw_show_page(page);
    // The page slides in, and where its tiles are is only true once it has
    // arrived: the handles are drawn again then.
    for (const ms of [450, 900])
      setTimeout(() => {
        if (!drag && !freeDrag) drawOverlay();
      }, ms);
  }
  writeJson();
  $("look").value = ["studio", "os7"].includes(doc.look) ? doc.look : "soft";
  $("icons").value = doc.icons === "regular" ? "regular" : "bold";
  // The accent every tile follows: the page's own colour, or the theme's.
  $("tint-wrap").hidden = kind !== 0 && kind !== 4;
  const light = doc.theme === "light";
  const fallback =
    doc.look === "studio" ? (light ? "#006650" : "#00de9d") : light ? "#e8590c" : "#ffb347";
  const accent = kind === 4 ? themeColour("accent") : (doc.accent ?? doc.palette?.accent);
  $("tint").value = /^#[0-9a-f]{3}$/i.test(accent ?? "")
    ? accent.replace(/[0-9a-f]/gi, "$&$&")
    : /^#[0-9a-f]{6}$/i.test(accent ?? "")
      ? accent
      : fallback;
  $("tint-reset").hidden = !doc.accent;
  {
    // A cadence the list does not have (an agent's, say) is shown as it is.
    const wake = $("wake");
    const asked = Number(doc.wake_every) > 0 ? String(Math.round(Number(doc.wake_every))) : "";
    wake.querySelector("[data-own]")?.remove();
    if (asked && ![...wake.options].some((o) => o.value === asked)) {
      const own = new Option(`Every ${asked} s`, asked);
      own.dataset.own = "";
      wake.add(own);
    }
    wake.value = asked;
  }
  {
    // Resting is a lit screen's business: paper has no light to turn down.
    const rest = doc.rest ?? {},
      after = Number(rest.after) > 0 ? String(Math.round(Number(rest.after))) : "",
      select = $("rest");
    $("rest-wrap").hidden = $("night-wrap").hidden = kind !== 0;
    select.querySelector("[data-own]")?.remove();
    if (after && ![...select.options].some((o) => o.value === after)) {
      const own = new Option(`After ${after} s`, after);
      own.dataset.own = "";
      select.add(own);
    }
    select.value = after;
    $("night").value = !rest.night ? "" : Number(rest.night.level) > 0 ? "dim" : "off";
  }
  drawKeys();
  drawSent();
  drawAlerts();
  $("orient").value = doc.orientation === "portrait" ? "portrait" : "landscape";
  $("theme").value = doc.theme_id ?? (doc.theme === "light" ? "=light" : "=dark");
  if (!$("theme").value) $("theme").value = "=dark";
  $("accent").value = String(doc.theme_accent ?? 1);
  $("accent-wrap").hidden = (kind !== 0 && kind !== 3 && kind !== 4) || !doc.theme_id;
  drawPages();
  drawSteppers();
  drawOverlay();
  drawInspector();
  drawTree();
  // A grid page with nothing on it says how to begin.
  $("blank").hidden = !(grid() && !kids().length) || tryIt;
}

function goToPage(i) {
  page = i;
  sel = -1;
  deep = null;
  refresh();
}

// A tile to another page: it keeps its keys, so what it shows and does goes with it.
function moveToPage(index, to) {
  const from = page,
    target = doc.pages[to]?.root;
  if (to === from || target?.type !== "grid" || isSheet(doc.pages[to]))
    return status("A tile can be moved to a page laid out on a grid.");
  const node = kids()[index],
    source = grid();
  const span = [Math.min(spanOf(node)[0], target.cols), Math.min(spanOf(node)[1], target.rows)];
  const draft = { ...target };
  let at = vacancy(draft, span);
  while (!at && draft.rows < 12) {
    draft.rows++;
    at = vacancy(draft, span);
  }
  if (!at) return status("That page is full. Free some space before moving this tile.");
  change(() => {
    source.children.splice(index, 1);
    if (autoArrange()) placeTiles(source, arrangeGrid(source));
    page = to;
    target.rows = draft.rows;
    node.at = at;
    node.span = span;
    target.children.push(node);
    sel = target.children.length - 1;
    deep = null;
  });
  status(`Moved to ${pageName(doc.pages[to], to)}.`);
}

// The page under a point of the window, if it is one of the strip's.
function pageUnder(x, y) {
  const hit = document.elementFromPoint(x, y)?.closest?.("[data-ne-page]");
  return hit ? Number(hit.dataset.nePage) : -1;
}
let dragPage = -1;
function markDrop(to, anyPage = false) {
  for (const card of root.querySelectorAll("[data-ne-page]"))
    card.dataset.drop = Number(card.dataset.nePage) === to && (anyPage || to !== page) ? "1" : "0";
}

function drawPages() {
  // A name being typed in the strip is not drawn over: something may arrive
  // from the server meanwhile, and the strip is drawn when the name is done.
  if ($("pages").querySelector("input:focus")) return;
  const tw = 132,
    th = Math.round((tw * H) / W);
  const cards = doc.pages.map((p, i) => {
    // A page a hold opens is the server's making and has no place in the strip
    // until it is the one being looked at.
    if (isSheet(p) && i !== page) return "";
    const picture = el("canvas", { width: tw * 2, height: th * 2 });
    picture.dataset.neThumb = String(i);
    paintThumb(picture); // the one it had, until it is drawn again
    const name = el("span", {}, (opensFromTap(p) ? "↳ " : "") + pageName(p, i));
    const card = el(
      "button",
      {
        type: "button",
        className: "ne-page",
        role: "tab",
        draggable: !isSheet(p),
        title: opensFromTap(p)
          ? "No swipe lands on this page: it opens from " +
            (openers(p)[0]?.says ?? "a tap, once something is told to open it") +
            ". Double-click the name to rename."
          : "Click to open, double-click the name to rename, drag to reorder",
        onclick: () => goToPage(i),
      },
      picture,
      name
    );
    card.dataset.nePage = String(i);
    card.setAttribute("aria-selected", String(i === page));
    // Its name, changed where it stands.
    name.addEventListener("dblclick", (e) => {
      e.stopPropagation();
      const input = el("input", {
        type: "text",
        value: p.title ?? "",
        placeholder: pageName(p, i),
      });
      let over = false;
      const done = (keep) => {
        if (over) return; // taking the field away blurs it, which would end it twice
        over = true;
        const to = input.value.trim();
        input.blur();
        // The page by its id: the document may have been made anew since.
        const named = doc.pages.find((q) => q.id === p.id);
        if (keep && named && to !== (named.title ?? ""))
          return change(() => {
            if (to) named.title = to;
            else delete named.title;
          });
        drawPages();
      };
      input.addEventListener("click", (ev) => ev.stopPropagation());
      input.addEventListener("keydown", (ev) => {
        ev.stopPropagation();
        if (ev.key === "Enter") done(true);
        if (ev.key === "Escape") done(false);
      });
      input.addEventListener("blur", () => done(true));
      name.replaceWith(input);
      input.focus();
      input.select();
    });
    // The pages in another order: a page dragged onto another takes its place.
    card.addEventListener("dragstart", (e) => {
      dragPage = i;
      e.dataTransfer.setData("text/plain", "page");
      e.dataTransfer.effectAllowed = "move";
    });
    card.addEventListener("dragend", () => {
      dragPage = -1;
      markDrop(-1);
    });
    // A component dragged from the palette can be let go on a page here.
    card.addEventListener("dragover", (e) => {
      if (!dragType && (dragPage < 0 || dragPage === i || isSheet(p))) return;
      e.preventDefault();
      markDrop(i, dragPage >= 0);
    });
    card.addEventListener("dragleave", () => markDrop(-1));
    card.addEventListener("drop", (e) => {
      if (dragPage >= 0 && dragPage !== i) {
        e.preventDefault();
        const from = dragPage,
          here = doc.pages[page].id;
        dragPage = -1;
        return change(() => {
          const [moved] = doc.pages.splice(from, 1);
          doc.pages.splice(i, 0, moved);
          page = doc.pages.findIndex((q) => q.id === here);
        });
      }
      if (!dragType) return;
      e.preventDefault();
      if (isSheet(p)) return;
      const type = dragType,
        entity = dragEntity;
      endInsert();
      page = i;
      sel = -1;
      deep = null;
      refresh();
      addNode(type, null, entity);
    });
    return card;
  });
  const adder = el(
    "button",
    {
      type: "button",
      className: "ne-page ne-page-add",
      title: "A new page: blank, or begun from a template",
      onclick: newPage,
    },
    phIcon("plus"),
    el("span", {}, "New page")
  );
  $("pages").replaceChildren(...cards, adder);
  thumbsSoon();
}

function drawSteppers() {
  const current = grid(),
    spacing = $("spacing");
  $("flow").checked = autoArrange();
  $("flow").disabled = spacing.disabled = !current;
  $("pack").disabled = !kids().length;
  $("fit-page").disabled = tryIt || !kids().length || isSheet(doc.pages[page]);
  spacing.querySelector("[data-custom]")?.remove();
  const gap = String(current?.gap ?? 14);
  if (![...spacing.options].some((o) => o.value === gap)) {
    const custom = new Option("Custom · " + gap, gap);
    custom.dataset.custom = "";
    spacing.add(custom);
  }
  spacing.value = gap;
  for (const box of root.querySelectorAll("[data-ne-step]")) {
    const prop = box.dataset.neStep,
      g = grid(),
      axis = prop === "cols" ? 0 : 1;
    if (!g) {
      box.replaceChildren(el("output", { textContent: "–" }));
      continue;
    }
    const step = (by) => () => {
      const next = g[prop] + by;
      if (next < 1 || next > 6) return;
      if (kids().some((n) => n.at && n.at[axis] + spanOf(n)[axis] > next))
        return status("A component is in the way. Move or shrink it first.");
      status("");
      change(() => {
        g[prop] = next;
      });
    };
    const less = el("button", { type: "button", textContent: "−", onclick: step(-1) });
    const more = el("button", { type: "button", textContent: "+", onclick: step(1) });
    less.setAttribute("aria-label", "Fewer");
    more.setAttribute("aria-label", "More");
    box.replaceChildren(less, el("output", { textContent: g[prop] }), more);
  }
}

// The page's cells in CSS pixels of the overlay, from the renderer's own rectangle of the grid.
function cells() {
  const g = grid(),
    r = rect(-1);
  if (!g || !r) return null;
  const s = overlay.clientWidth / W,
    gap = Math.round(((g.gap ?? 14) * tn._tnw_scale_pct()) / 100);
  const cw = (r.w - gap * (g.cols - 1)) / g.cols,
    ch = (r.h - gap * (g.rows - 1)) / g.rows;
  return {
    box: (c, row, cs = 1, rs = 1) => ({
      left: (r.x + c * (cw + gap)) * s,
      top: (r.y + row * (ch + gap)) * s,
      width: (cs * cw + (cs - 1) * gap) * s,
      height: (rs * ch + (rs - 1) * gap) * s,
    }),
    at: (x, y) => [
      Math.max(0, Math.min(g.cols - 1, Math.floor((x / s - r.x + gap / 2) / (cw + gap)))),
      Math.max(0, Math.min(g.rows - 1, Math.floor((y / s - r.y + gap / 2) / (ch + gap)))),
    ],
  };
}

const place = (node, box) =>
  Object.assign(node.style, {
    left: box.left + "px",
    top: box.top + "px",
    width: box.width + "px",
    height: box.height + "px",
  });

function drawOverlay() {
  if (sel < 0 || deep || tryIt) selectedTiles = [];
  tileTools();
  overlay.hidden = tryIt;
  overlay.replaceChildren();
  $("drop-hint").textContent = "";
  ghost = null;
  const g = grid(),
    geo = cells();
  $("stage-hint").textContent = tryIt
    ? "Hold a tile or tap its handle for details. Press Escape to close."
    : g
      ? "Drag to move or swap · Drag an edge to resize · Shift-click to select several"
      : isFree(rootNode())
        ? "Click to pick, Shift-click or drag round to pick several. Drags snap to edges and middles; Alt places freely, Shift keeps to one line. Arrows nudge."
        : "Click to pick a part of this page. Its layout is edited under Scene JSON.";
  if (!g || !geo) return drawPick();
  for (let r = 0; r < g.rows; r++)
    for (let c = 0; c < g.cols; c++)
      if (fits(c, r, 1, 1)) {
        const cell = el("div", { className: "ne-cell" });
        place(cell, geo.box(c, r));
        // A cell with nothing on it offers to take something.
        const add = el("button", { type: "button", className: "ne-cell-add" }, phIcon("plus"));
        add.setAttribute("aria-label", "Add here, row " + (r + 1) + ", column " + (c + 1));
        add.title = "Add something here";
        add.addEventListener("click", () => addHere([c, r]));
        cell.append(add);
        overlay.append(cell);
      }
  kids().forEach((n, i) => {
    if (!n.at) return;
    const node = el("div", { className: "ne-node" });
    node.dataset.index = i;
    node.tabIndex = 0;
    node.setAttribute("role", "button");
    node.setAttribute("aria-label", "Edit " + describe(n));
    node.onkeydown = (event) => {
      if (event.key !== "Enter" && event.key !== " ") return;
      event.preventDefault();
      if (event.shiftKey) return toggleTile(i);
      selectedTiles = [];
      sel = i;
      deep = null;
      if (matchMedia("(max-width: 900px)").matches) showLeftTab("element");
      drawOverlay();
      drawInspector();
      drawTree();
      overlay.querySelector('[data-index="' + i + '"]')?.focus();
    };
    node.dataset.sel = selection().includes(i) ? "1" : "0";
    node.setAttribute("aria-pressed", String(node.dataset.sel === "1"));
    place(node, geo.box(n.at[0], n.at[1], ...spanOf(n)));
    if (i === sel && selection().length === 1)
      for (const edge of ["r", "b"]) {
        const bar = el("div", { className: "ne-edge" });
        bar.dataset.edge = edge;
        node.append(bar);
      }
    if (i === sel && selection().length === 1) node.append(el("div", { className: "ne-handle" }));
    overlay.append(node);
  });
  updateAvailability();
  drawPick();
}

// Annotate stale data only while editing. Never change the saved value or
// substitute a guessed device state (especially for locks).
function updateAvailability() {
  if (tryIt || !grid()) return;
  for (const tile of overlay.querySelectorAll(".ne-node")) {
    const n = kids()[Number(tile.dataset.index)];
    if (!n?.entity) continue;
    const entity = ha.entities.find((e) => e.entity_id === n.entity);
    const label = ha.error
      ? "Offline"
      : !ha.configured
        ? ""
        : !entity || entity.state === "unavailable"
          ? "Unavailable"
          : entity.state === "unknown"
            ? "Unknown"
            : "";
    if (label) tile.dataset.availability = label;
    else delete tile.dataset.availability;
    tile.setAttribute("aria-label", "Edit " + describe(n) + (label ? ", " + label : ""));
  }
}

function showGhost(box, bad, label, source = -1) {
  ghost ??= overlay.appendChild(el("div", { className: "ne-ghost" }));
  place(ghost, box);
  ghost.dataset.bad = bad ? "1" : "0";
  ghost.dataset.label = label;
  if (source >= 0) previewTile(ghost, source);
}
// Reuse the already painted tiles. Moving the pointer never rewires a device.
function previewTile(target, source) {
  if (target.dataset.source === String(source)) return;
  const r = rect(source);
  if (!r || r.w <= 0 || r.h <= 0) return;
  const preview = el("canvas", { width: r.w, height: r.h });
  preview.getContext("2d").drawImage(canvas, r.x, r.y, r.w, r.h, 0, 0, r.w, r.h);
  target.replaceChildren(preview);
  target.dataset.source = source;
}
// Render only when the snapped size changes. The secondary renderer
// keeps the original scene, hit targets and undo history untouched.
function previewSizeChange(d) {
  const picture = overlay.querySelector(".ne-layout-preview");
  if (!mini || !d.ok) return picture?.remove();
  const key = [d.index, ...d.at, ...d.span].join("/");
  if (picture?.dataset.size === key) return;
  const copy = structuredClone(doc.pages[page]);
  copy.root.children[d.index].span = d.span;
  placeTiles(copy.root, d.reflow);
  const pages = [...doc.pages];
  pages[page] = copy;
  paintLayout({ ...doc, pages }, page, key);
}
function paintLayout(scene, index, key) {
  let picture = overlay.querySelector(".ne-layout-preview");
  if (!mini || !loadMini(scene)) return picture?.remove();
  drawMini(index);
  picture ??= overlay.insertBefore(
    el("canvas", { className: "ne-layout-preview", width: W, height: H }),
    overlay.firstChild
  );
  picture.dataset.size = key;
  picture.getContext("2d").drawImage(miniShot, 0, 0);
}
const dropGhost = () => {
  overlay.querySelector(".ne-layout-preview")?.remove();
  $("drop-hint").textContent = "";
  ghost?.remove();
  ghost = null;
  for (const preview of overlay.querySelectorAll(".ne-ghost-swap, .ne-reflow")) preview.remove();
};

// ---- any node, wherever it is -------------------------------------------------

const rootNode = () => doc.pages[page]?.root;
const nodeAt = (path) => path.reduce((n, i) => n?.children?.[i], rootNode());
const isFree = (n) => n?.type === "box" && (!n.layout || n.layout === "free");
const designPx = (glassPx) => Math.round((glassPx * 100) / tn._tnw_scale_pct());

function rectAt(path) {
  const p = withString(path.join("/"), (text) => tn._tnw_node_rect(text));
  if (!p) return null;
  const [x, y, w, h] = tn.HEAP32.subarray(p >> 2, (p >> 2) + 4);
  return { x, y, w, h };
}

// The innermost node under a point of the overlay.
function hitPath(e) {
  const [x, y] = local(e),
    s = W / overlay.clientWidth;
  const p = tn._tnw_node_at(Math.round(x * s), Math.round(y * s));
  if (!p) return null;
  const text = tn.UTF8ToString(p);
  return text === "" ? [] : text.split("/").map(Number);
}

// A tap area lies over other things and cannot be seen, so a click that
// lands on one picks what is drawn under it: the topmost part at that point
// which is not itself a tap area. The tap area is picked from Layers.
function underTapArea(e, path) {
  if (path && path.length && !isTapArea(nodeAt(path))) return path;
  const [x, y] = local(e),
    s = W / overlay.clientWidth,
    px = x * s,
    py = y * s;
  let found = null;
  const walk = (node, at) =>
    (node.children ?? []).forEach((child, i) => {
      const here = [...at, i],
        r = isTapArea(child) ? null : rectAt(here);
      if (r && px >= r.x && px < r.x + r.w && py >= r.y && py < r.y + r.h) found = here;
      walk(child, here);
    });
  walk(rootNode(), []);
  return found ?? path;
}

// What the left sheet shows: the page's layers, or one of the two steps away
// from them (adding a part, the screen's settings).
function showLeftTab(name) {
  if (name !== "element") $("tabs").dataset.tab = name;
  root.dataset.ptab = name === "add" ? "add" : name === "element" ? "element" : "layers";
  for (const b of root.querySelectorAll("[data-ne-tab]"))
    b.setAttribute("aria-pressed", String(b.dataset.neTab === name));
}
for (const b of root.querySelectorAll("[data-ne-tab]"))
  b.onclick = () => showLeftTab(b.dataset.neTab);
function toggleTools(open) {
  $("tools").classList.toggle("is-open", open);
  $("more").setAttribute("aria-expanded", String(open));
}
$("more").onclick = () => toggleTools(!$("tools").classList.contains("is-open"));
document.addEventListener("click", (e) => {
  if (e.target.closest("[data-ne-more]")) return;
  if (
    !e.target.closest("[data-ne-tools]") ||
    e.target.closest("[data-ne-setup-open], [data-ne-share], [data-ne-demo], [data-ne-screens]")
  )
    toggleTools(false);
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && $("tools").classList.contains("is-open")) {
    toggleTools(false);
    $("more").focus();
  }
});

function pickDeep(path) {
  selectedTiles = [];
  queueMicrotask(drawTree);
  many = []; // a part picked alone; pickAlso and the marquee pick several
  sel = -1;
  deep = path && path.length ? path : null;
  showLeftTab("layers");
  if (deep && deep.length === 1 && grid()) {
    sel = deep[0];
    deep = null;
  }
  drawOverlay();
  drawInspector();
}

// The frame round the node picked, with a corner to size it by when it stands
// in a box that places its children freely.
function drawPick() {
  const together = tryIt ? [] : group();
  drawAlign(together.length);
  if (!deep || tryIt) return;
  const s = overlay.clientWidth / W;
  if (together.length) {
    // Parts picked together: a frame round each, and any of them drags them all.
    for (const path of together) {
      const r = rectAt(path);
      if (!r) continue;
      const pick = el("div", { className: "ne-pick" });
      place(pick, { left: r.x * s, top: r.y * s, width: r.w * s, height: r.h * s });
      pick.dataset.free = "1";
      pick.dataset.member = path.join("/");
      overlay.append(pick);
    }
    return;
  }
  const r = rectAt(deep);
  if (!r) return;
  const pick = el("div", { className: "ne-pick" });
  place(pick, { left: r.x * s, top: r.y * s, width: r.w * s, height: r.h * s });
  if (isFree(nodeAt(deep.slice(0, -1)))) {
    pick.dataset.free = "1";
    pick.append(el("div", { className: "ne-handle" }));
  }
  overlay.append(pick);
}

// Where a node stands in its box, in design pixels, whatever it is anchored to.
function placeOf(path) {
  const r = rectAt(path),
    pr = rectAt(path.slice(0, -1)),
    parent = nodeAt(path.slice(0, -1));
  if (!r || !pr) return null;
  const pad = Number(parent.pad) || 0;
  return {
    x: designPx(r.x - pr.x) - pad,
    y: designPx(r.y - pr.y) - pad,
    w: designPx(r.w),
    h: designPx(r.h),
  };
}

// ---- free pages: snapping, guides, several parts at once -----------------------
//
// A part dragged or sized on a free page snaps, unless Alt is held: its edges
// and its middle go to the box's edges, padding and middle (the glass's too, on
// the page itself), to the edges and middles of the parts beside it in the same
// box, to an even gap between two neighbours, and else to steps of eight. Thin
// lines show what it snapped to. Shift keeps a move to one axis.

// Within this many pixels of the screen a line takes hold, whatever the zoom.
const SNAP_REACH = 6;
const GRID_STEP = 8;
// Parts picked together with `deep`, side by side in one free box, in the order
// they were picked. They count only while `deep` is one of them.
let many = [];
let marquee = null;
const samePath = (a, b) =>
  Boolean(a && b) && a.length === b.length && a.every((v, i) => v === b[i]);
function group() {
  if (!deep || many.length < 2 || !many.some((p) => samePath(p, deep))) return [];
  const parent = deep.slice(0, -1);
  if (!isFree(nodeAt(parent))) return [];
  return many.filter((p) => samePath(p.slice(0, -1), parent) && nodeAt(p));
}
// Design pixels for one pixel of the screen, as the stage is now drawn.
const designPerScreen = () => (W * 100) / (overlay.clientWidth * tn._tnw_scale_pct());

// What a free box offers to snap to, in the design pixels its children are
// placed in (from the inside of its padding). A line is { v, from, to }: where
// it is on its axis and how far it runs along the other.
function snapLines(parentPath, skip) {
  const pr = rectAt(parentPath),
    parent = nodeAt(parentPath);
  const xs = [],
    ys = [],
    sibs = [];
  if (!pr) return { xs, ys, sibs };
  const pad = Number(parent.pad) || 0,
    w = designPx(pr.w),
    h = designPx(pr.h);
  const frame = (x0, y0, x1, y1) => {
    for (const v of [x0, (x0 + x1) / 2, x1]) xs.push({ v: Math.round(v), from: y0, to: y1 });
    for (const v of [y0, (y0 + y1) / 2, y1]) ys.push({ v: Math.round(v), from: x0, to: x1 });
  };
  frame(-pad, -pad, w - pad, h - pad);
  if (pad > 0) frame(0, 0, w - 2 * pad, h - 2 * pad);
  if (!parentPath.length) {
    // The page: the glass's own edges and middle, outside the page's padding.
    const gx = designPx(-pr.x) - pad,
      gy = designPx(-pr.y) - pad;
    frame(gx, gy, gx + designPx(W), gy + designPx(H));
  }
  (parent.children ?? []).forEach((_, i) => {
    const path = [...parentPath, i];
    if (skip.some((p) => samePath(p, path))) return;
    const r = placeOf(path);
    if (!r || r.w <= 0 || r.h <= 0) return;
    sibs.push(r);
    for (const v of [r.x, r.x + r.w / 2, r.x + r.w])
      xs.push({ v: Math.round(v), from: r.y, to: r.y + r.h });
    for (const v of [r.y, r.y + r.h / 2, r.y + r.h])
      ys.push({ v: Math.round(v), from: r.x, to: r.x + r.w });
  });
  return { xs, ys, sibs };
}

// An even gap: a place between the nearest neighbours on either side (that
// overlap it across the axis) where the gaps to both are the same.
function gapLine(b, sibs, axis) {
  const [p, s, q, t] = axis === "x" ? ["x", "w", "y", "h"] : ["y", "h", "x", "w"];
  const across = sibs.filter((r) => r[q] < b[q] + b[t] && b[q] < r[q] + r[t]);
  const before = across
    .filter((r) => r[p] + r[s] <= b[p] + b[s] / 2)
    .sort((m, n) => n[p] + n[s] - (m[p] + m[s]))[0];
  const after = across.filter((r) => r[p] >= b[p] + b[s] / 2).sort((m, n) => m[p] - n[p])[0];
  if (!before || !after) return null;
  const v = (before[p] + before[s] + after[p] - b[s]) / 2;
  if (v < before[p] + before[s]) return null;
  return { v: Math.round(v), gap: { before, after } };
}

// The nearest line within reach of a rectangle's edges or middle, on one axis.
function snapAxis(start, size, lines, reach, feats) {
  let best = null;
  for (const f of feats)
    for (const l of lines) {
      const d = l.v - (start + size * f);
      if (Math.abs(d) <= reach && (!best || Math.abs(d) < Math.abs(best.d))) best = { d, line: l };
    }
  return best;
}

// Snap a moved or sized rectangle; it comes back with the lines it is on.
function snapRect(b, lines, sizing, keep) {
  const reach = SNAP_REACH * designPerScreen(),
    guides = [],
    gaps = [];
  for (const axis of ["x", "y"]) {
    const [p, s] = axis === "x" ? ["x", "w"] : ["y", "h"];
    if (keep[axis]) continue;
    const pool = [...(axis === "x" ? lines.xs : lines.ys)];
    const feats = sizing ? [1] : [0, 0.5, 1];
    const even = sizing ? null : gapLine(b, lines.sibs, axis);
    let hit = snapAxis(b[p], b[s], pool, reach, feats);
    const evenHit = even && Math.abs(even.v - b[p]) <= reach ? { d: even.v - b[p], even } : null;
    if (evenHit && (!hit || Math.abs(evenHit.d) < Math.abs(hit.d))) hit = evenHit;
    if (hit) {
      if (sizing) b[s] = Math.max(GRID_STEP, Math.round(b[s] + hit.d));
      else b[p] = Math.round(b[p] + hit.d);
      if (hit.even) gaps.push({ axis, ...hit.even.gap });
    } else if (sizing)
      b[s] = Math.max(GRID_STEP, Math.round((b[p] + b[s]) / GRID_STEP) * GRID_STEP - b[p]);
    else b[p] = Math.round(b[p] / GRID_STEP) * GRID_STEP;
    // Every line the rectangle now lies on is shown, not only the one it went to.
    const on = sizing ? [b[p] + b[s]] : [b[p], b[p] + b[s] / 2, b[p] + b[s]];
    for (const l of pool) if (on.some((v) => Math.abs(v - l.v) < 0.5)) guides.push({ axis, ...l });
  }
  return { guides, gaps };
}

function startFreeDrag(e, sizing) {
  const paths = sizing ? [deep] : group().length ? group() : [deep];
  const items = paths.map((path) => ({ path, at: placeOf(path) }));
  if (items.some((it) => !it.at)) return;
  const parent = deep.slice(0, -1),
    pr = rectAt(parent);
  if (!pr) return;
  const x0 = Math.min(...items.map((it) => it.at.x)),
    y0 = Math.min(...items.map((it) => it.at.y));
  const box = {
    x: x0,
    y: y0,
    w: Math.max(...items.map((it) => it.at.x + it.at.w)) - x0,
    h: Math.max(...items.map((it) => it.at.y + it.at.h)) - y0,
  };
  freeDrag = {
    sizing,
    from: local(e),
    items,
    box,
    now: { ...box },
    moved: false,
    lines: snapLines(parent, paths),
    origin: { x: pr.x, y: pr.y, pad: Number(nodeAt(parent).pad) || 0 },
    layer: null,
  };
  try {
    overlay.setPointerCapture(e.pointerId);
  } catch {
    /* a pointer that is already gone */
  }
  e.preventDefault();
}

function moveFreeDrag(e) {
  const d = freeDrag,
    [x, y] = local(e),
    s = W / overlay.clientWidth;
  let dx = designPx((x - d.from[0]) * s),
    dy = designPx((y - d.from[1]) * s);
  const keep = { x: false, y: false };
  // Shift keeps a move to the axis it has gone furthest along.
  if (e.shiftKey && !d.sizing) {
    if (Math.abs(dx) >= Math.abs(dy)) keep.y = true;
    else keep.x = true;
    if (keep.y) dy = 0;
    else dx = 0;
  }
  const b = d.sizing
    ? { ...d.box, w: Math.max(GRID_STEP, d.box.w + dx), h: Math.max(GRID_STEP, d.box.h + dy) }
    : { ...d.box, x: d.box.x + dx, y: d.box.y + dy };
  const snapped = e.altKey ? { guides: [], gaps: [] } : snapRect(b, d.lines, d.sizing, keep);
  d.now = b;
  d.moved = b.x !== d.box.x || b.y !== d.box.y || b.w !== d.box.w || b.h !== d.box.h;
  drawSnap(d, snapped);
}

// The ghosts where the parts would go, the guides they are on, and where they are.
function drawSnap(d, { guides, gaps }) {
  if (!d.layer?.isConnected) d.layer = overlay.appendChild(el("div", { className: "ne-snap" }));
  const k = overlay.clientWidth / W,
    unit = (tn._tnw_scale_pct() / 100) * k,
    o = d.origin;
  const cx = (v) => (o.x * k + (o.pad + v) * unit).toFixed(1),
    cy = (v) => (o.y * k + (o.pad + v) * unit).toFixed(1);
  const b = d.now,
    shift = [b.x - d.box.x, b.y - d.box.y];
  const box = (r, cls) => {
    const g = el("div", { className: cls });
    place(g, {
      left: cx(r.x),
      top: cy(r.y),
      width: (r.w * unit).toFixed(1),
      height: (r.h * unit).toFixed(1),
    });
    return g;
  };
  const marks = d.sizing
    ? [box(b, "ne-ghost")]
    : d.items.map((it) =>
        box({ ...it.at, x: it.at.x + shift[0], y: it.at.y + shift[1] }, "ne-ghost")
      );
  const line = (axis, v, from, to, cls = "ne-guide") => {
    const g = el("div", { className: cls });
    g.dataset.axis = axis;
    if (axis === "x")
      place(g, { left: cx(v), top: cy(from), width: 0, height: (to - from) * unit });
    else place(g, { left: cx(from), top: cy(v), width: (to - from) * unit, height: 0 });
    return g;
  };
  const seen = new Set();
  for (const gd of guides) {
    const [lo, hi] =
      gd.axis === "x"
        ? [Math.min(gd.from, b.y), Math.max(gd.to, b.y + b.h)]
        : [Math.min(gd.from, b.x), Math.max(gd.to, b.x + b.w)];
    const key = `${gd.axis}${gd.v}:${lo}:${hi}`;
    if (seen.has(key)) continue;
    seen.add(key);
    marks.push(line(gd.axis, gd.v, lo, hi));
  }
  // An even gap: a short mark across each of the two gaps, with its size.
  for (const gp of gaps) {
    const along = gp.axis === "x" ? "y" : "x",
      size = gp.axis === "x" ? "h" : "w",
      p = gp.axis,
      s = gp.axis === "x" ? "w" : "h";
    const mid = b[along] + b[size] / 2;
    for (const [a0, a1] of [
      [gp.before[p] + gp.before[s], b[p]],
      [b[p] + b[s], gp.after[p]],
    ]) {
      const m = line(along, mid, a0, a1, "ne-gap");
      m.dataset.gap = String(Math.round(a1 - a0));
      marks.push(m);
    }
  }
  const label = el("div", {
    className: "ne-measure",
    textContent: `x ${b.x}  y ${b.y}  ${b.w} × ${b.h}`,
  });
  const below = Number(cy(b.y + b.h)) + 6;
  Object.assign(label.style, {
    left: cx(b.x) + "px",
    top: (below + 22 > overlay.clientHeight ? Number(cy(b.y)) - 26 : below) + "px",
  });
  marks.push(label);
  d.layer.replaceChildren(...marks);
}

function endFreeDrag() {
  const d = freeDrag;
  freeDrag = null;
  d?.layer?.remove();
  dropGhost();
  if (!d?.moved) return;
  const shift = [d.now.x - d.box.x, d.now.y - d.box.y];
  change(() => {
    for (const it of d.items) {
      const node = nodeAt(it.path);
      // Its place is now said from the box's top left corner, in pixels.
      if (!d.sizing || (node.anchor && node.anchor !== "top-left")) {
        delete node.anchor;
        node.x = it.at.x + shift[0];
        node.y = it.at.y + shift[1];
      }
      if (d.sizing) {
        node.w = d.now.w;
        node.h = d.now.h;
      }
    }
  });
}

// Shift and a click picks a part beside the one picked, or lets it go again.
function pickAlso(path) {
  if (!deep || !path?.length) return pickDeep(path);
  const parent = deep.slice(0, -1);
  if (path.length > parent.length + 1 && samePath(path.slice(0, parent.length), parent))
    path = path.slice(0, parent.length + 1);
  if (!isFree(nodeAt(parent)) || !samePath(path.slice(0, -1), parent)) return pickDeep(path);
  let now = group().length ? group() : [deep];
  now = now.some((p) => samePath(p, path)) ? now.filter((p) => !samePath(p, path)) : [...now, path];
  if (!now.length) return pickDeep(null);
  pickDeep(now[now.length - 1]);
  many = now.length > 1 ? now : [];
  drawOverlay();
}

// A rectangle dragged out from an empty place on a free page picks what it touches.
function startMarquee(e) {
  marquee = { from: local(e), el: overlay.appendChild(el("div", { className: "ne-marquee" })) };
  try {
    overlay.setPointerCapture(e.pointerId);
  } catch {
    /* a pointer that is already gone */
  }
  e.preventDefault();
}
function marqueeBox(e) {
  const [x, y] = local(e),
    [fx, fy] = marquee.from;
  return {
    left: Math.min(x, fx),
    top: Math.min(y, fy),
    width: Math.abs(x - fx),
    height: Math.abs(y - fy),
  };
}
function moveMarquee(e) {
  marquee.box = marqueeBox(e);
  // The overlay may have been drawn again under it (new values came).
  if (!marquee.el.isConnected) overlay.append(marquee.el);
  place(marquee.el, marquee.box);
}
function endMarquee() {
  const m = marquee;
  marquee = null;
  m.el.remove();
  const b = m.box;
  if (!b || b.width < 4 || b.height < 4) return;
  const s = W / overlay.clientWidth,
    x0 = b.left * s,
    y0 = b.top * s,
    x1 = (b.left + b.width) * s,
    y1 = (b.top + b.height) * s;
  const hits = [];
  (rootNode().children ?? []).forEach((child, i) => {
    const r = rectAt([i]);
    if (!r) return;
    // A tap area most often lies over everything: it is taken only when wholly inside.
    const inside = r.x >= x0 && r.y >= y0 && r.x + r.w <= x1 && r.y + r.h <= y1;
    const touches = r.x < x1 && x0 < r.x + r.w && r.y < y1 && y0 < r.y + r.h;
    if (isTapArea(child) ? inside : touches) hits.push([i]);
  });
  if (!hits.length) return;
  pickDeep(hits[hits.length - 1]);
  many = hits.length > 1 ? hits : [];
  drawOverlay();
}

// ---- several parts: align, distribute, tidy ------------------------------------

// Each of these is one change, so one undo puts it all back.
function arrange(how) {
  const paths = group();
  if (paths.length < 2) return;
  const parts = paths.map((path) => ({ path, at: placeOf(path) })).filter((p) => p.at);
  if (parts.length < 2) return;
  const left = Math.min(...parts.map((p) => p.at.x)),
    top = Math.min(...parts.map((p) => p.at.y)),
    right = Math.max(...parts.map((p) => p.at.x + p.at.w)),
    bottom = Math.max(...parts.map((p) => p.at.y + p.at.h));
  const to = new Map(parts.map((p) => [p, { ...p.at }]));
  const spread = (p, s) => {
    const order = [...parts].sort((a, b) => a.at[p] - b.at[p]);
    const first = order[0].at[p],
      last = Math.max(...order.map((q) => q.at[p] + q.at[s]));
    const gap = (last - first - order.reduce((sum, q) => sum + q.at[s], 0)) / (order.length - 1);
    let at = first;
    for (const q of order) {
      to.get(q)[p] = Math.round(at);
      at += q.at[s] + gap;
    }
  };
  const lead = parts[0].at;
  for (const p of parts) {
    const t = to.get(p);
    if (how === "left") t.x = left;
    if (how === "centre") t.x = Math.round((left + right) / 2 - p.at.w / 2);
    if (how === "right") t.x = right - p.at.w;
    if (how === "top") t.y = top;
    if (how === "middle") t.y = Math.round((top + bottom) / 2 - p.at.h / 2);
    if (how === "bottom") t.y = bottom - p.at.h;
    if (how === "width") t.w = lead.w;
    if (how === "height") t.h = lead.h;
  }
  if (how === "across") spread("x", "w");
  if (how === "down") spread("y", "h");
  if (how === "tidy") tidy(parts, to);
  putParts(parts, to);
}

// Edges and middles that nearly line up (within four design pixels) are put on
// the line most of them already share. A part moves once on each axis at most.
const TIDY_REACH = 4;
function tidy(parts, to) {
  for (const [p, s] of [
    ["x", "w"],
    ["y", "h"],
  ]) {
    const moved = new Set();
    for (const f of [0, 1, 0.5]) {
      const feats = parts.map((q) => ({ q, v: q.at[p] + q.at[s] * f }));
      for (const a of feats) {
        if (moved.has(a.q)) continue;
        const near = feats.filter((b) => !moved.has(b.q) && Math.abs(b.v - a.v) <= TIDY_REACH);
        if (near.length < 2) continue;
        // The line: the value most of them are already on, the smaller on a tie.
        const count = new Map();
        for (const b of near) count.set(b.v, (count.get(b.v) ?? 0) + 1);
        const line = [...count].sort((m, n) => n[1] - m[1] || m[0] - n[0])[0][0];
        for (const b of near) {
          if (b.v === line) continue;
          to.get(b.q)[p] = Math.round(b.q.at[p] + line - b.v);
          moved.add(b.q);
        }
      }
    }
  }
}

function putParts(parts, to) {
  const differs = parts.some((p) => ["x", "y", "w", "h"].some((k) => to.get(p)[k] !== p.at[k]));
  if (!differs) return status("They are already in line.");
  status("");
  change(() => {
    for (const p of parts) {
      const node = nodeAt(p.path),
        t = to.get(p);
      delete node.anchor;
      node.x = t.x;
      node.y = t.y;
      if (t.w !== p.at.w) node.w = t.w;
      if (t.h !== p.at.h) node.h = t.h;
    }
  });
}

// Delete with several picked takes them all, as one change.
function removeGroup() {
  const paths = [...group()].sort((a, b) => b[b.length - 1] - a[a.length - 1]);
  change(() => {
    for (const path of paths) {
      const [gone] = nodeAt(path.slice(0, -1)).children.splice(path[path.length - 1], 1);
      if (gone?.id) forget(gone.id);
      dropUnused(graphKeys(gone));
    }
    sel = -1;
    deep = null;
    many = [];
  });
}

// The bar over the stage while two or more parts are picked together.
const ALIGNS = [
  ["left", "align-left", "Align left edges"],
  ["centre", "align-center-horizontal", "Align centres across"],
  ["right", "align-right", "Align right edges"],
  ["top", "align-top", "Align top edges"],
  ["middle", "align-center-vertical", "Align middles"],
  ["bottom", "align-bottom", "Align bottom edges"],
  null,
  ["across", "arrows-horizontal", "Spread evenly across"],
  ["down", "arrows-vertical", "Spread evenly down"],
  ["width", "arrows-out-line-horizontal", "Same width as the first picked"],
  ["height", "arrows-out-line-vertical", "Same height as the first picked"],
  null,
  ["tidy", "magnet", "Tidy: put what nearly lines up on the line"],
];
let alignBar = null;
function drawAlign(count) {
  if (!alignBar) {
    alignBar = el("div", { className: "zoombar ne-align" });
    alignBar.setAttribute("role", "toolbar");
    alignBar.setAttribute("aria-label", "Arrange the parts picked");
    alignBar.append(
      el("span", { className: "zlab", textContent: "" }),
      ...ALIGNS.map((a) => {
        if (!a) return el("span", { className: "zsep" });
        const [how, icon, title] = a;
        const b = el("button", { type: "button", className: "zb", title }, phIcon(icon));
        b.dataset.neAlign = how;
        b.setAttribute("aria-label", title);
        b.addEventListener("click", () => arrange(how));
        return b;
      })
    );
    root.querySelector(".ne-desk").append(alignBar);
  }
  alignBar.hidden = count < 2;
  // It stands where the hint is: the hint gives way while it is there.
  $("stage-hint").style.visibility = count < 2 ? "" : "hidden";
  alignBar.firstChild.textContent = `${count} picked`;
  for (const b of alignBar.querySelectorAll("[data-ne-align=across], [data-ne-align=down]"))
    b.disabled = count < 3;
}

// A thin outline of whatever is under the pointer, so it can be seen what a
// click would pick before it is made.
let hover = null;
function showHover(e) {
  if (tryIt || drag || freeDrag) return;
  const path = hitPath(e);
  const r = path && path.length ? rectAt(path) : null;
  if (!r) {
    hover?.remove();
    hover = null;
    return;
  }
  if (!hover?.isConnected) hover = overlay.appendChild(el("div", { className: "ne-hover" }));
  const s = overlay.clientWidth / W;
  place(hover, { left: r.x * s, top: r.y * s, width: r.w * s, height: r.h * s });
}
overlay.addEventListener("pointerleave", () => {
  hover?.remove();
  hover = null;
});

const LAYOUT_NAMES = { card: "Card", row: "Row", col: "Column", grid: "Grid", space: "Space" };
const LAYER_ICONS = { card: "cards", row: "rows", col: "columns", stack: "stack", space: "minus" };
// A box that draws nothing and holds nothing: a place to tap, laid over
// whatever is under it.
const isTapArea = (n) =>
  n?.type === "box" &&
  !n.children?.length &&
  !n.fill &&
  !n.border &&
  Boolean(n.opens || n.action || n.do || n.hold);
// What a picture shows, in a word or two: the camera's name, the dashboard's.
const pictureWord = (n) => {
  const of = doc?.sources?.[n.bind]?.picture;
  if (!of) return "";
  if (of.ha) return ha.entities.find((e) => e.entity_id === of.ha)?.name ?? of.ha;
  return pictureName(of);
};
const kindName = (n) =>
  isTapArea(n)
    ? "Tap area"
    : n.type === "image" && n.live
      ? "Camera"
      : (TYPES[n.type]?.name ?? FREE_PARTS[n.type]?.[0] ?? LAYOUT_NAMES[n.type] ?? n.type);
const describe = (n) => {
  if (isTapArea(n)) {
    const to = doc.pages.find((p) => p.id === n.opens);
    return "Tap area" + (to ? " · opens " + pageName(to) : "");
  }
  const word =
    n.label ||
    n.text ||
    (n.type === "image" && pictureWord(n)) ||
    (n.children?.length ? `${n.children.length} inside` : "") ||
    n.icon;
  return kindName(n) + (word ? " · " + String(word).slice(0, 24) : "");
};
const layerIcon = (n) =>
  isTapArea(n)
    ? "hand-tap"
    : n.type === "image"
      ? n.live
        ? "video-camera"
        : "image"
      : (TYPES[n.type]?.ui ?? FREE_PARTS[n.type]?.[1] ?? LAYER_ICONS[n.type] ?? "square");

// A part put out of sight while the page is worked on, so what lies under it
// can be reached. It is the editor's own business: nothing of it is saved, and
// the screen and Try it show the part as ever.
const hiddenParts = new Set();
const hideKey = (path) => doc.pages[page].id + ":" + path.join("/");
const unhide = () => {
  for (const key of [...hiddenParts])
    if (key.startsWith(doc.pages[page].id + ":")) hiddenParts.delete(key);
};

// One part to another's place among the parts of the same box.
let dragLayer = null;
function moveLayer(from, to) {
  if (from.length !== to.length || from.slice(0, -1).join() !== to.slice(0, -1).join()) return;
  const parent = nodeAt(from.slice(0, -1)),
    a = from[from.length - 1],
    b = to[to.length - 1];
  if (a === b || !parent?.children) return;
  change(() => {
    parent.children.splice(b, 0, parent.children.splice(a, 1)[0]);
    unhide();
    sel = -1;
    deep = [...from.slice(0, -1), b];
  });
}

// Every part of the page as a list, the one in front first, each a click away.
function drawTree() {
  const box = $("treebox");
  if (box.querySelector("input:focus")) return;
  const here = doc.pages[page],
    g = grid();
  const name = el("input", {
    type: "text",
    className: "ne-layer-page",
    value: here.title ?? "",
    placeholder: pageName(here, page),
    title: "This page's name",
    disabled: isSheet(here),
    onchange: (e) => {
      const to = e.target.value.trim();
      e.target.blur();
      change(() => {
        if (to) here.title = to;
        else delete here.title;
      });
    },
  });
  name.setAttribute("aria-label", "This page's name");
  const head = el(
    "button",
    {
      type: "button",
      className: "ne-layer ne-layer-top",
      title: "The page itself: its name, what is behind it, its touches",
      onclick: () => pickDeep(null),
    },
    phIcon(g ? "squares-four" : "frame-corners"),
    el("span", { textContent: g ? `Page, a grid ${g.cols} by ${g.rows}` : "Page, drawn freely" })
  );
  if (!deep && sel < 0) head.setAttribute("aria-current", "true");
  const rows = [];
  const walk = (node, path, depth) => {
    let order = (node.children ?? []).map((_, i) => i);
    // What is drawn last lies in front, and is listed first. A grid's tiles
    // lie side by side, and are listed as they are read.
    if (isFree(node)) order.reverse();
    else if (node === g)
      order.sort((a, b) => {
        const [ac, ar] = node.children[a].at ?? [0, 0],
          [bc, br] = node.children[b].at ?? [0, 0];
        return ar - br || ac - bc;
      });
    for (const i of order) {
      const child = node.children[i],
        at = [...path, i];
      const picked = deep
        ? deep.join() === at.join() || group().some((p) => p.join() === at.join())
        : at.length === 1 && g && selection().includes(i);
      const row = el("div", { className: "ne-layer" });
      row.style.paddingLeft = 4 + depth * 14 + "px";
      row.dataset.path = at.join("/");
      if (picked) row.setAttribute("aria-current", "true");
      row.append(
        el(
          "button",
          {
            type: "button",
            className: "ne-layer-main",
            title: describe(child),
            onclick: (e) => (e.shiftKey && g && at.length === 1 ? toggleTile(i) : pickDeep(at)),
          },
          phIcon(layerIcon(child)),
          el("span", { textContent: describe(child) })
        ),
        ...partMarks(child, at)
      );
      if (isFree(node)) {
        const key = hideKey(at),
          off = hiddenParts.has(key);
        if (off) row.dataset.off = "1";
        const eye = el(
          "button",
          {
            type: "button",
            className: "ne-layer-eye",
            title: off
              ? "Show it again"
              : "Out of sight while you work, to reach what is under it. The screen still shows it.",
            onclick: () => {
              if (off) hiddenParts.delete(key);
              else hiddenParts.add(key);
              refresh();
            },
          },
          phIcon(off ? "eye-slash" : "eye")
        );
        eye.setAttribute("aria-label", off ? "Show it again" : "Hide while editing");
        eye.setAttribute("aria-pressed", String(off));
        row.append(eye);
      }
      if (node !== g) {
        // Its order among the parts of its box: dragged onto another, it takes
        // that one's place.
        row.draggable = true;
        row.addEventListener("dragstart", (e) => {
          dragLayer = at;
          e.dataTransfer.setData("text/plain", "layer");
          e.dataTransfer.effectAllowed = "move";
        });
        row.addEventListener("dragend", () => {
          dragLayer = null;
        });
        const takes = () =>
          dragLayer &&
          dragLayer.length === at.length &&
          dragLayer.slice(0, -1).join() === path.join() &&
          dragLayer.join() !== at.join();
        row.addEventListener("dragover", (e) => {
          if (!takes()) return;
          e.preventDefault();
          row.dataset.drop = "1";
        });
        row.addEventListener("dragleave", () => delete row.dataset.drop);
        row.addEventListener("drop", (e) => {
          if (!takes()) return;
          e.preventDefault();
          const from = dragLayer;
          dragLayer = null;
          moveLayer(from, at);
        });
      }
      rows.push(row);
      walk(child, at, depth + 1);
    }
  };
  if (rootNode()) walk(rootNode(), [], 0);
  box.replaceChildren(
    name,
    el(
      "div",
      { className: "ne-tree" },
      head,
      ...(rows.length
        ? rows
        : [
            el("p", {
              className: "ne-hint",
              textContent: "Nothing on this page yet. Add something with the button above.",
            }),
          ])
    )
  );
}

// A grid page becomes one drawn freely: every component stays where it is, now
// placed by its own pixels, so it can be dragged and sized without the cells.
function freeThePage() {
  const g = grid(),
    pr = rectAt([]);
  if (!g || !pr) return;
  const placed = g.children.map((_, i) => rectAt([i]));
  change(() => {
    const here = doc.pages[page];
    here.root = {
      type: "box",
      children: g.children.map((child, i) => {
        const r = placed[i];
        const next = { ...child };
        delete next.at;
        delete next.span;
        return r
          ? {
              ...next,
              x: designPx(r.x - pr.x),
              y: designPx(r.y - pr.y),
              w: designPx(r.w),
              h: designPx(r.h),
            }
          : next;
      }),
    };
    sel = -1;
  });
}

// What can be put in a box that is drawn freely, and what each starts as.
const FREE_PARTS = {
  box: ["Box", "square", { w: 160, h: 100, radius: 12, border: "#000000", border_width: 2 }],
  text: ["Text", "text-t", { text: "Text", font: "semibold", font_size: 24 }],
  icon: ["Icon", "star", { icon: "star", size: 32 }],
  key: ["Key", "hand-tap", { icon: "power", size: 64 }],
  bar: ["Bar", "minus", { w: 200, bind: "", size: 12 }],
  arc: ["Ring", "circle-notch", { w: 90, h: 90, start: 135, end: 45, width: 8 }],
  graph: ["Graph", "chart-line-up", { w: 320, h: 160, ...structuredClone(TYPES.graph.node) }],
  stepper: ["Stepper", "plus-minus", { w: 240, bind: "", min: 0, max: 100, step: 1 }],
  segments: ["Segments", "rows", { w: 300, options: ["One", "Two", "Three"], bind: "" }],
  hue: ["Colour strip", "palette", { w: 300, h: 40, bind: "" }],
  // A place to tap that draws nothing: laid over a picture, say, to open a page.
  tap: ["Tap area", "hand-tap", { w: 160, h: 100 }, "box"],
  line: [
    "Line",
    "line-segment",
    {
      points: [
        [0, 0],
        [120, 0],
      ],
      width: 3,
    },
  ],
};

function addFree(type, into) {
  const box = nodeAt(into);
  if (!isFree(box)) return;
  change(() => {
    box.children ??= [];
    const part = { type: FREE_PARTS[type][3] ?? type, x: 24, y: 24 };
    Object.assign(part, structuredClone(FREE_PARTS[type][2]));
    // A tap area is one for what it opens: the first other page, until told.
    const to = doc.pages.find((p, i) => i !== page && !isSheet(p) && p.id);
    if (type === "tap" && to) part.opens = to.id;
    box.children.push(part);
    sel = -1;
    deep = [...into, box.children.length - 1];
  });
}

const freeAdders = (into) => [
  el("h2", { textContent: "Add here" }),
  el(
    "div",
    { className: "ne-adders" },
    ...Object.entries(FREE_PARTS).map(([type, [name, ui]]) =>
      el(
        "button",
        { type: "button", title: name, onclick: () => addFree(type, into) },
        phIcon(ui),
        name
      )
    )
  ),
];

// The fields a part is edited by. "color" is a colour of the scene: a hex, or a
// name from the theme (text, card, accent ...).
const colour = (prop, label) => ({ prop, label, kind: "color" });
const FONTS = ["regular", "semibold", "display", "outfit", "pixel", "pixel-bold", "dot"].map(
  (f) => [f, f]
);
const LOOK = [
  colour("fill", "Fill"),
  colour("border", "Border"),
  number("border_width", "Border width", 2),
  text("radius", "Radius", "0, or full"),
  colour("color", "Text colour"),
];
const PART_FIELDS = {
  text: [
    text("text", "Text"),
    text("bind", "Shows value"),
    choice("font", "Face", [["", "As the page"], ...FONTS]),
    number("font_size", "Size"),
    colour("color", "Colour"),
    choice("align", "Sits", [
      ["left", "Left"],
      ["center", "Centre"],
      ["right", "Right"],
    ]),
    text("unit", "Unit after a number"),
  ],
  icon: [text("icon", "Icon"), number("size", "Size", 24), colour("color", "Colour")],
  key: [
    text("icon", "Icon"),
    text("label", "Word under it"),
    number("size", "Size", 44),
    text("action", "Action"),
    flag("hold", "Needs a long press", false),
  ],
  box: [
    ...LOOK,
    text("action", "Action"),
    text("bind", "Follows value"),
    flag("toggle", "Is a switch", false),
    flag("hold", "Needs a long press", false),
    choice("layout", "Lays out", [
      ["", "Freely"],
      ["row", "In a row"],
      ["col", "In a column"],
    ]),
  ],
  bar: [
    text("bind", "Shows value"),
    number("min", "From", 0),
    number("max", "To", 100),
    number("size", "Thickness", 8),
    text("action", "Action when dragged"),
  ],
  arc: [
    text("bind", "Fills to value"),
    number("start", "From angle", 0),
    number("end", "To angle", 360),
    number("width", "Thickness", 4),
    colour("color", "Colour"),
    colour("track", "Track"),
  ],
  // What it shows is its series and its time range (graphRows); these are how
  // the graph around them looks.
  graph: [
    flag("axes", "Axes", false),
    flag("grid", "Grid", false),
    flag("legend", "Legend", false),
    flag("stacked", "Stacked bars", false),
    flag("scrub", "Touch to read", false),
  ],
  stepper: [
    text("bind", "Value"),
    text("action", "Action"),
    number("min", "From", 0),
    number("max", "To", 100),
    number("step", "Step", 1),
    text("unit", "Unit"),
    number("size", "Key size", 64),
  ],
  segments: [text("bind", "Value"), text("action", "Action"), number("size", "Height", 56)],
  hue: [
    text("bind", "Value"),
    text("action", "Action"),
    number("size", "Height", 28),
    number("saturation", "Saturation", 100),
  ],
  line: [number("width", "Thickness", 2), colour("color", "Colour")],
  image: [
    flag("live", "Plays as video (a camera)", false),
    choice("quality", "Video", [
      ["", "Sharp"],
      ["medium", "Balanced"],
      ["low", "Smooth"],
    ]),
    number("every", "A new still every (seconds)"),
    flag("open", "Opens to the whole screen on a tap", false),
    flag("frame", "In a card", true),
  ],
};

// Which of the inspector's sections a part's field belongs under. A tile's own
// fields (TYPES) are all part of how it looks.
const SHOWS_PROPS = new Set([
  "text",
  "bind",
  "history",
  "history2",
  "unit",
  "min",
  "max",
  "step",
  "kind",
  "range",
  "live",
  "quality",
  "every",
  "open",
]);
const VALUE_PROPS = new Set(["bind", "history", "history2"]);
const secOf = (f) =>
  ["action", "hold", "toggle"].includes(f.prop)
    ? "touch"
    : f.prop === "layout"
      ? "place"
      : SHOWS_PROPS.has(f.prop)
        ? "shows"
        : "look";

// A key nothing in the scene has yet: value_1, tap_2.
function freshKey(stem) {
  let n = 1;
  while (
    [doc.data, doc.sources, doc.actions].some((part) => `${stem}_${n}` in part) ||
    doc.pages.some((p) => p.id === `${stem}_${n}`)
  )
    n++;
  return `${stem}_${n}`;
}

// What a part does to something of the house: a key or a box presses it, and
// a bar, a stepper, a strip of choices or of colours sends it the new value.
function actionFor(type, entity) {
  const d = entity.domain,
    eid = entity.entity_id;
  if (type === "hue") return { ha: "light.turn_on", entity_id: eid, value_key: "hs_color" };
  if (type === "segments")
    return d === "climate"
      ? { ha: "climate.set_hvac_mode", entity_id: eid, value_key: "hvac_mode" }
      : { ha: `${d}.select_option`, entity_id: eid, value_key: "option" };
  if (type === "bar" || type === "stepper") {
    const level = LEVELS[d];
    if (level) return { ha: level[1], entity_id: eid, value_key: level[2] };
    if (d === "climate" || d === "water_heater")
      return { ha: `${d}.set_temperature`, entity_id: eid, value_key: "temperature" };
    return { ha: `${d}.set_value`, entity_id: eid, value_key: "value" };
  }
  const press = {
    scene: "scene.turn_on",
    script: "script.turn_on",
    button: "button.press",
    input_button: "input_button.press",
    automation: "automation.trigger",
    lock: "lock.lock",
    cover: "cover.toggle",
    media_player: "media_player.media_play_pause",
  }[d];
  return { ha: press ?? "homeassistant.toggle", entity_id: eid };
}
// An action in a few plain words: "Toggle · Hall lamp".
function actionWords(spec) {
  if (!spec) return "";
  if (spec.todo) return "Ticks an item of a list";
  if (spec.set) return "Changes a value the server keeps";
  if (!spec.ha) return "An action of the scene";
  const did = String(spec.ha).split(".").pop().replace(/_/g, " ");
  const what =
    ha.entities.find((e) => e.entity_id === spec.entity_id)?.name ?? spec.entity_id ?? "";
  return did.charAt(0).toUpperCase() + did.slice(1) + (what ? " · " + what : "");
}

// A page's name: the one it was given, else its id put in words, else its number.
const autoId = (id) => /^(page[a-z0-9]*|p\d+|\d+)$/i.test(id ?? "");
function pageName(p, i = doc.pages.indexOf(p)) {
  if (p?.title) return p.title;
  if (p?.id && !autoId(p.id) && !isSheet(p)) {
    const words = p.id.replace(/[_-]+/g, " ").trim();
    return words.charAt(0).toUpperCase() + words.slice(1);
  }
  return `Page ${i + 1}`;
}
// Whatever opens a page on a tap or a hold: where it is and what it is called.
function openers(target) {
  const found = [];
  doc.pages.forEach((p, i) => {
    if (p === target || isSheet(p)) return;
    const walk = (node) => {
      if (!node) return;
      if (node.opens === target.id || node.hold?.opens === target.id)
        found.push({ page: i, says: `${describe(node)}, on ${pageName(p, i)}` });
      (node.children ?? []).forEach(walk);
    };
    walk(p.root);
  });
  return found;
}
// A page no swipe lands on: it is opened from something tapped.
const opensFromTap = (p) => Boolean(p.detail || p.hidden);

// ---- moving and sizing --------------------------------------------------------

const local = (e) => {
  const r = overlay.getBoundingClientRect();
  return [e.clientX - r.left, e.clientY - r.top];
};

overlay.addEventListener("pointerdown", (e) => {
  if (e.button !== 0) return;
  if (e.target.closest(".ne-cell-add")) return; // a button of its own
  // A finger on something not yet picked only picks it, so a swipe still
  // scrolls the desk: what is picked can then be dragged.
  const touch = e.pointerType === "touch";
  const frame = e.target.closest(".ne-pick");
  if (frame && deep) {
    if (e.shiftKey && frame.dataset.member)
      return pickAlso(frame.dataset.member.split("/").map(Number));
    if (e.shiftKey) return pickAlso(underTapArea(e, hitPath(e)));
    // The node already picked: drag it (with any picked beside it), or size it
    // by its corner, in a free box.
    if (isFree(nodeAt(deep.slice(0, -1))))
      startFreeDrag(e, e.target.classList.contains("ne-handle"));
    return;
  }
  if (!grid()) {
    // A page drawn freely: a click picks what is under it, and can drag it at once.
    const path = underTapArea(e, hitPath(e));
    if (e.shiftKey && path?.length) return pickAlso(path);
    pickDeep(path);
    // From an empty place, a drag picks what it goes round.
    if (!deep && isFree(rootNode()) && !touch) return startMarquee(e);
    if (deep && isFree(nodeAt(deep.slice(0, -1))) && !touch) startFreeDrag(e, false);
    return;
  }
  const target = e.target.closest(".ne-node");
  if (!target) {
    if (sel !== -1) {
      sel = -1;
      deep = null;
      drawOverlay();
      drawInspector();
    }
    return;
  }
  const index = Number(target.dataset.index),
    geo = cells(),
    n = kids()[index];
  if (matchMedia("(max-width: 900px)").matches) showLeftTab("element");
  if (e.shiftKey || e.metaKey || e.ctrlKey) return toggleTile(index);
  if (selection().length > 1) selectTiles([index]);
  if (touch && sel !== index) {
    sel = index;
    deep = null;
    drawOverlay();
    drawInspector();
    return;
  }
  const [c, r] = geo.at(...local(e));
  const edge = e.target.closest(".ne-edge")?.dataset.edge;
  drag = {
    kind: edge || e.target.classList.contains("ne-handle") ? "size" : "move",
    // Which way a size goes: across ("r"), down ("b"), or both from the corner.
    edge: edge ?? "rb",
    index,
    grab: [c - n.at[0], r - n.at[1]],
    at: n.at,
    span: spanOf(n),
    swap: -1,
    ok: false,
    moved: false,
    again: sel === index,
    path: hitPath(e),
  };
  if (sel !== index) {
    sel = index;
    drawOverlay();
    drawInspector();
  }
  try {
    overlay.setPointerCapture(e.pointerId);
  } catch {
    /* a pointer that is already gone */
  }
  e.preventDefault();
});

overlay.addEventListener("pointermove", (e) => {
  if (marquee) return moveMarquee(e);
  if (freeDrag) return moveFreeDrag(e);
  if (!drag) return showHover(e);
  const geo = cells(),
    g = grid(),
    n = kids()[drag.index],
    [c, r] = geo.at(...local(e));
  let at = n.at,
    span = spanOf(n);
  drag.swap = -1;
  if (drag.kind === "move") {
    at = [
      Math.max(0, Math.min(g.cols - span[0], c - drag.grab[0])),
      Math.max(0, Math.min(g.rows - span[1], r - drag.grab[1])),
    ];
    // Over another tile of the same size, where this one would not fit: they swap.
    const over = kids().findIndex((o, j) => {
      if (j === drag.index || !o.at) return false;
      const [oc, or] = o.at,
        [ocs, ors] = spanOf(o);
      return c >= oc && c < oc + ocs && r >= or && r < or + ors;
    });
    const other = kids()[over];
    if (
      other &&
      !fits(at[0], at[1], span[0], span[1], drag.index) &&
      spanOf(other)[0] === span[0] &&
      spanOf(other)[1] === span[1]
    ) {
      at = other.at;
      drag.swap = over;
    }
  } else {
    // Cell by cell, from the edge or the corner taken hold of.
    const least = leastOf(n.type, g);
    span = [
      drag.edge.includes("r") ? Math.max(least[0], c - at[0] + 1) : span[0],
      drag.edge.includes("b") ? Math.max(least[1], r - at[1] + 1) : span[1],
    ];
  }
  drag.at = at;
  drag.span = span;
  drag.ok = drag.swap >= 0 || fits(at[0], at[1], span[0], span[1], drag.index);
  drag.moved =
    at[0] !== n.at[0] || at[1] !== n.at[1] || span[0] !== spanOf(n)[0] || span[1] !== spanOf(n)[1];
  drag.reflow = null;
  if (drag.moved && !drag.ok && autoArrange()) {
    drag.reflow =
      drag.kind === "size"
        ? arrangeGrid(g, drag.index, span)
        : planSlot(g, at, span, drag.index)?.reflow;
    drag.ok = !!drag.reflow;
  }
  if (drag.moved) {
    const label = !drag.ok
      ? "No room"
      : drag.swap >= 0
        ? "Swap"
        : drag.kind === "size"
          ? span.join(" × ")
          : "Move";
    showGhost(geo.box(...at, ...span), !drag.ok, label, drag.kind === "move" ? drag.index : -1);
    ghost.dataset.swap = drag.swap >= 0 ? "1" : "0";
    if (drag.kind === "size" || drag.reflow) previewSizeChange(drag);
    else overlay.querySelector(".ne-layout-preview")?.remove();
    // A reflow previews exactly the moves that release will commit.
    const moved = new Set();
    drag.reflow?.forEach((pos, i) => {
      if (i === drag.index) return;
      const tile = kids()[i];
      if (pos[0] === tile.at[0] && pos[1] === tile.at[1]) return;
      const other = overlay.querySelector('[data-index="' + i + '"]');
      if (!other) return;
      const box = geo.box(...pos, ...spanOf(tile));
      const preview =
        overlay.querySelector('[data-reflow="' + i + '"]') ??
        overlay.appendChild(el("div", { className: "ne-ghost ne-reflow" }));
      preview.dataset.reflow = i;
      place(preview, box);
      if (!mini) previewTile(preview, i);
      moved.add(preview);
    });
    for (const preview of overlay.querySelectorAll(".ne-reflow"))
      if (!moved.has(preview)) preview.remove();
    // Where the other tile would go.
    let back = overlay.querySelector(".ne-ghost-swap");
    if (drag.swap >= 0) {
      back ??= overlay.appendChild(el("div", { className: "ne-ghost ne-ghost-swap" }));
      place(back, geo.box(n.at[0], n.at[1], span[0], span[1]));
      previewTile(back, drag.swap);
    } else back?.remove();
  } else dropGhost();
});

function endDrag(e) {
  if (marquee) return endMarquee();
  if (freeDrag) return endFreeDrag();
  const d = drag;
  drag = null;
  markDrop(-1);
  const over = d?.kind === "move" && e?.clientX != null ? pageUnder(e.clientX, e.clientY) : -1;
  if (over >= 0 && over !== page) {
    dropGhost();
    return moveToPage(d.index, over);
  }
  if (!d) return;
  const bounds = overlay.getBoundingClientRect();
  if (
    e.clientX < bounds.left ||
    e.clientX > bounds.right ||
    e.clientY < bounds.top ||
    e.clientY > bounds.bottom
  )
    return dropGhost();
  if (d.moved && d.ok)
    change(() => {
      const n = kids()[d.index];
      if (d.swap >= 0) {
        const other = kids()[d.swap];
        [n.at, other.at] = [other.at, n.at];
        return;
      }
      placeTiles(grid(), d.reflow);
      n.at = d.at;
      n.span = d.span;
    });
  else dropGhost();
  // A click on a component that was already picked picks what is under it.
  if (!d.moved && d.again && d.path && d.path.length > 1) pickDeep(d.path);
}
overlay.addEventListener("pointerup", endDrag);
// While a tile is dragged, the page under the pointer says it would take it.
document.addEventListener("pointermove", (e) => {
  if (drag?.kind === "move") markDrop(pageUnder(e.clientX, e.clientY));
});
overlay.addEventListener("dblclick", (e) => {
  if (!grid()) return;
  const path = hitPath(e);
  if (path && path.length > 1) pickDeep(path);
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && drag) {
    drag = null;
    dropGhost();
    markDrop(-1);
  }
});
overlay.addEventListener("pointercancel", () => {
  drag = freeDrag = marquee = null;
  dropGhost();
  markDrop(-1);
  drawOverlay();
});

// From the palette: a click adds at the first free cells, a drag at the cell it is dropped on.
let dragType = null,
  dragEntity = null,
  dragRoom = null;

function endInsert() {
  dragRoom = dragType = dragEntity = null;
  delete root.dataset.inserting;
  dropGhost();
  markDrop(-1);
}

// Incoming tiles use temporary keys in the second renderer. No edits,
// calls to HA, or previous values from the tile being replaced.
function previewNode(model, type, entity, at, span, original = null) {
  const node = {
    ...structuredClone(original?.type === type ? original : TYPES[type].node),
    id: newId(),
    type,
    at,
    span,
  };
  if (original?.accent) {
    if (String(original.accent).startsWith("@")) delete node.accent;
    else node.accent = original.accent;
  }
  if (entity) node.label = entity.name;
  wire(node, entity, model);
  for (const [key, src] of Object.entries(model.sources)) {
    if (!src.ha || !owns(node.id, key)) continue;
    const e =
      src.ha === entity?.entity_id ? entity : ha.entities.find((item) => item.entity_id === src.ha);
    const missing = !e || e.state == null || ["unknown", "unavailable"].includes(e.state);
    let value = missing ? null : src.attribute ? e.preview?.[src.attribute] : e.state;
    if (
      value != null &&
      typeof value === "string" &&
      value.trim() &&
      Number.isFinite(Number(value))
    )
      value = Number(value);
    if (src.percent_of && typeof value === "number")
      value = Math.round((value * 100) / src.percent_of);
    if (src.on_state) value = value === src.on_state;
    model.data[key] = value ?? (src.lock_status ? "unavailable" : null);
  }
  return node;
}
function previewInsert(geo, spot, target) {
  const { where, span, reflow } = spot;
  const index = kids().indexOf(target);
  const key = ["insert", index, ...where, ...span].join("/");
  if (overlay.querySelector(".ne-layout-preview")?.dataset.size === key) return;
  const model = { data: {}, sources: {}, actions: {} };
  const copy = structuredClone(doc.pages[page]);
  const node = previewNode(model, spot.type ?? dragType, dragEntity, where, span, target);
  placeTiles(copy.root, reflow);
  if (index < 0) copy.root.children.push(node);
  else copy.root.children[index] = node;
  const pages = [...doc.pages];
  pages[page] = copy;
  paintLayout({ ...doc, pages, data: { ...doc.data, ...model.data } }, page, key);
  const verb = target ? "Replace with" : "Add";
  const name = dragEntity?.name ?? TYPES[dragType].name;
  const unavailable = dragEntity && ["unavailable", "unknown"].includes(dragEntity.state);
  $("drop-hint").textContent =
    verb +
    " " +
    name +
    (unavailable ? " · " + dragEntity.state : "") +
    (reflow ? " · Move neighbours" : "");
  showGhost(geo.box(...where, ...span), false, verb + " · " + name);
}

function previewRoom() {
  if (overlay.querySelector(".ne-layout-preview")?.dataset.size === "room") return;
  const { name, things } = dragRoom;
  const types = things.map(typeFor);
  const layouts = roomLayouts(types, true);
  const model = { data: {}, sources: {}, actions: {} };
  const first = layouts[0];
  const preview = gridPage("preview", name, first.cols, first.rows);
  if (grid()?.gap != null) preview.root.gap = grid().gap;
  preview.root.children = first.children.map((t) =>
    previewNode(model, types[t.i], things[t.i], t.at, t.span)
  );
  paintLayout({ ...doc, pages: [preview], data: model.data }, 0, "room");
  $("drop-hint").textContent =
    name +
    " · " +
    things.length +
    (things.length === 1 ? " tile" : " tiles") +
    " · " +
    (layouts.length === 1 ? "1 page" : layouts.length + " pages");
}

function dropTarget(e) {
  if (!dragEntity) return null;
  const node = kids()[Number(e.target.closest(".ne-node")?.dataset.index)];
  const t = TYPES[node?.type];
  return node?.id && t && t.entity !== false && !t.alone ? node : null;
}
function dropPlan(e) {
  const geo = cells();
  if (!geo) return null;
  const at = geo.at(...local(e));
  const target = dropTarget(e);
  const spot = target ? replacementSpot(target, dragEntity) : placement(dragType, at);
  return { geo, at, target, spot: target && !spot.ok ? null : spot };
}
overlay.addEventListener("dragover", (e) => {
  if (!doc || tryIt || isSheet(doc.pages[page])) return;
  if (dragRoom) {
    e.preventDefault();
    return previewRoom();
  }
  if (!dragType || !grid()) return;
  e.preventDefault();
  const plan = dropPlan(e);
  if (!plan) return;
  const { geo, at, target, spot } = plan;
  if (spot) return previewInsert(geo, spot, target);
  dropGhost();
  showGhost(geo.box(...(target?.at ?? at), ...(target ? spanOf(target) : [1, 1])), true, "No room");
});
overlay.addEventListener("dragleave", (e) => {
  if (!overlay.contains(e.relatedTarget)) dropGhost();
});
overlay.addEventListener("drop", (e) => {
  if (!doc || tryIt || isSheet(doc.pages[page])) return;
  if (dragRoom) {
    e.preventDefault();
    const room = dragRoom;
    endInsert();
    return addRooms([room], true, true);
  }
  if (!dragType || !grid()) return;
  e.preventDefault();
  const type = dragType,
    entity = dragEntity,
    plan = dropPlan(e);
  endInsert();
  if (!plan?.spot) return status("That control will not fit here. Choose another space.");
  if (plan.target) {
    selectTiles([kids().indexOf(plan.target)]);
    bindEntity(plan.target, entity);
  } else addNode(type, plan.at, entity);
});

function drawPalette() {
  const button = ([type, T]) => {
    const b = el(
      "button",
      { type: "button", draggable: true, onclick: () => addNode(type) },
      phIcon(T.ui),
      T.name
    );
    b.addEventListener("dragstart", (e) => {
      dragType = type;
      root.dataset.inserting = "1";
      e.dataTransfer.setData("text/plain", type);
      e.dataTransfer.effectAllowed = "copy";
    });
    b.addEventListener("dragend", endInsert);
    return b;
  };
  const group = (name, title) => [
    el("h3", { className: "ne-palette-head", textContent: title }),
    ...Object.entries(TYPES)
      .filter(([, T]) => T.group === name)
      .map(button),
  ];
  $("palette").replaceChildren(...group("show", "Show"), ...group("control", "Control"));
}

// The + on an empty cell: what goes there is chosen from the palette's own list,
// or from the house.
async function addHere(at) {
  const items = Object.entries(TYPES)
    .filter(([, T]) => T.group === "show" || T.group === "control")
    .map(([type, T]) => ({
      value: type,
      label: T.name,
      icon: T.ui,
      sub: T.group === "show" ? "Shows" : "Controls",
      search: (T.name + " " + type).toLowerCase(),
    }));
  if (ha.configured)
    items.unshift({
      value: "=ha",
      label: "From Home Assistant",
      icon: "house-line",
      sub: "A tile for something in your home",
      search: "home assistant entity",
    });
  const chosen = await pick("Add here", items);
  if (!chosen) return;
  if (chosen !== "=ha") return addNode(chosen, at);
  const entity = await pickEntity();
  if (entity) addNode(typeFor(entity), at, entity);
}

// ---- a new page, blank or begun from a template ---------------------------------

// A tile put on the page being looked at, inside a change: where it first fits,
// or where it is told to stand.
function putTile(type, entity, at = null, span = null, grow = true) {
  const T = TYPES[type],
    g = grid();
  span ??= [Math.min(T.span[0], g.cols), Math.min(T.span[1], g.rows)];
  at ??= firstFree(span[0], span[1]);
  while (!at && grow && g.rows < 12) {
    g.rows++; // no room: the page grows a row for it
    at = firstFree(span[0], span[1]);
  }
  if (!at) return null;
  const node = { type, id: newId(), at, span, ...structuredClone(T.node) };
  wire(node, entity);
  g.children.push(node);
  return node;
}
const freshPageId = (stem) => {
  let id = stem,
    n = 2;
  while (doc.pages.some((p) => p.id === id)) id = `${stem}_${n++}`;
  return id;
};
// The new page becomes the one looked at.
function openNewPage(made) {
  doc.pages.push(made);
  page = doc.pages.length - 1;
  sel = -1;
  deep = null;
}
const gridPage = (id, title, cols, rows) => ({
  id,
  title,
  root: { type: "grid", cols, rows, children: [] },
});

const TEMPLATES = [
  ["native", "Native widget", "A whole page drawn by the screen", "squares-four"],
  ["blank", "Blank page", "An empty grid to fill", "squares-four"],
  [
    "cameras",
    "Camera wall",
    "Every camera as a still. A tap opens one, playing, on the whole screen",
    "security-camera",
  ],
  ["room", "Room controls", "The lights, switches and heating you pick, a tile each", "lightbulb"],
  ["media", "Media player", "What is playing on one player, with its controls", "play-circle"],
  ["clock", "Clock and weather", "The time, and the weather beside it", "cloud-sun"],
  ["free", "Free page", "Nothing on it: draw it by the pixel", "pencil-simple"],
];

async function newPage() {
  const which = await pick(
    "New page",
    TEMPLATES.filter(([value]) => expert || value !== "free").map(([value, label, sub, icon]) => ({
      value,
      label,
      sub,
      icon,
      search: (label + " " + sub).toLowerCase(),
    }))
  );
  if (!which) return;
  const wide = W >= H;
  if (which === "native") return addNative(true);
  if (which === "blank") return change(() => openNewPage(blankPage()));
  if (which === "free")
    return change(() => openNewPage({ id: "page" + newId(), root: { type: "box", children: [] } }));
  if (!ha.configured)
    return status(
      "That page is made from Home Assistant, which is not set up on this server (Settings, Widgets, Home Assistant Core)."
    );
  if (which === "cameras") {
    const cameras = ha.entities.filter((e) => e.domain === "camera").slice(0, 12);
    if (!cameras.length) return status("Home Assistant has no cameras to show.");
    let cols = Math.ceil(Math.sqrt(cameras.length)),
      rows = Math.ceil(cameras.length / cols);
    if (!wide) [cols, rows] = [rows, cols];
    return change(() => {
      const wall = freshPageId("cameras");
      openNewPage(gridPage(wall, "Cameras", cols, rows));
      const views = [];
      for (const camera of cameras) {
        const tile = putTile("image", camera, null, [1, 1]);
        if (!tile) continue;
        // Its own page for the whole glass: the camera playing, and a tap
        // anywhere on it to come back.
        const view = freshPageId(tile.id + "_live");
        doc.sources[view] = { picture: { ha: camera.entity_id } };
        tile.opens = view;
        views.push({
          id: view,
          title: camera.name,
          hidden: true,
          pad: 0,
          root: {
            type: "box",
            fill: "#000000",
            children: [
              {
                type: "image",
                bind: view,
                frame: false,
                live: true,
                quality: "medium",
                x: 0,
                y: 0,
                w: "100%",
                h: "100%",
              },
              { type: "box", x: 0, y: 0, w: "100%", h: "100%", opens: wall },
            ],
          },
        });
      }
      doc.pages.push(...views);
    });
  }
  if (which === "media") {
    const player = await pickEntity(["media_player"], "Media player: which one", {
      accept: (e) => e.domain === "media_player",
    });
    if (!player) return;
    return change(() => {
      const [cols, rows] = wide ? [2, 2] : [2, 3];
      openNewPage(gridPage(freshPageId("player"), player.name, cols, rows));
      putTile("media", player, [0, 0], [cols, rows]);
    });
  }
  if (which === "clock") {
    const all = ha.entities.filter((e) => e.domain === "weather");
    const weather =
      all.length > 1
        ? await pickEntity(["weather"], "Clock and weather: which weather", {
            accept: (e) => e.domain === "weather",
          })
        : all[0];
    if (all.length > 1 && !weather) return;
    change(() => {
      const [cols, rows] = wide ? [4, 2] : [2, 4];
      openNewPage(gridPage(freshPageId("clock"), "Clock", cols, rows));
      putTile("clock", null, [0, 0], weather ? [2, 2] : [cols, rows]);
      if (weather) putTile("weather", weather, wide ? [2, 0] : [0, 2], [2, 2]);
    });
    if (!weather) status("Home Assistant has no weather to show, so the page has the clock alone.");
    return;
  }
  if (which === "room") {
    const things = await pickEntity(
      ["light", "switch", "climate", "cover", "fan"],
      "Room controls",
      { multiple: true }
    );
    if (!things?.length) return;
    addRoom("Room", things);
  }
}

// Refitting is an explicit edit. Merely trying another display never
// resizes pages. Keep the original tile IDs, actions and detail links.
$("fit-page").onclick = () => {
  const current = doc.pages[page],
    g = grid();
  if (!g || !kids().length || tryIt || isSheet(current)) return;
  const items = [...kids()];
  const [cols, rows] = previewSize().grid;
  const layouts = panelLayouts(
    cols,
    rows,
    items.map((n) => ({ type: n.type, span: TYPES[n.type]?.span ?? spanOf(n) }))
  );
  const title = pageName(current);
  change(() => {
    sel = -1;
    deep = null;
    for (const [i, layout] of layouts.entries()) {
      const children = layout.children
        .sort((a, b) => a.i - b.i)
        .map((t) => ({ ...items[t.i], at: t.at, span: t.span }));
      if (i === 0) current.root = { ...g, cols: layout.cols, rows: layout.rows, children };
      else {
        const extra = gridPage(
          freshPageId("room"),
          title + " " + (i + 1),
          layout.cols,
          layout.rows
        );
        if (g.gap != null) extra.root.gap = g.gap;
        extra.root.children = children;
        doc.pages.splice(page + i, 0, extra);
      }
    }
  });
  status(
    layouts.length === 1
      ? "Fitted this page to the preview screen."
      : "Fitted across " + layouts.length + " pages."
  );
};

function addRoom(name, things, automatic = false) {
  addRooms([{ name, things }], automatic);
}

function roomLayouts(types, compact, automatic = true) {
  const [cols, rows] = previewSize().grid;
  return panelLayouts(
    cols,
    rows,
    types.map((type) => ({ type: automatic ? type : null, span: TYPES[type].span })),
    { compact }
  );
}

function addRooms(rooms, automatic = true, compact = false) {
  const gap = grid()?.gap;
  let count = 0,
    pageCount = 0;
  // A room built on a pristine draft should be the first page people see.
  // Preserve deliberately blank pages in saved panels and edited drafts.
  const reuse =
    automatic &&
    savedMark === "0" &&
    !dirty() &&
    doc.pages.length === 1 &&
    grid() &&
    !kids().length;
  change(() => {
    const first = reuse ? 0 : doc.pages.length;
    for (const { name, things } of rooms) {
      count += things.length;
      const types = things.map(typeFor);
      const pages = roomLayouts(types, compact, automatic);
      for (const [i, layout] of pages.entries()) {
        if (reuse && !pageCount) {
          Object.assign(doc.pages[0], gridPage(doc.pages[0].id, name, layout.cols, layout.rows));
        } else
          openNewPage(
            gridPage(
              freshPageId("room"),
              i === 0 ? name : name + " " + (i + 1),
              layout.cols,
              layout.rows
            )
          );
        if (gap != null) grid().gap = gap;
        // Preserve manual selection order in the inspector even when a large
        // tile got its space first. Generated rooms open on their first page.
        if (!automatic) layout.children.sort((a, b) => a.i - b.i);
        pageCount++;
        for (const tile of layout.children) {
          const thing = things[tile.i];
          const node = putTile(types[tile.i], thing, tile.at, tile.span);
          if (thing.related) node.related = structuredClone(thing.related);
        }
      }
    }
    if (automatic) page = first;
  });
  status(
    "Added " +
      count +
      (count === 1 ? " tile" : " tiles") +
      (pageCount === 1 ? "." : " across " + pageCount + " pages.")
  );
}

// ---- pickers -----------------------------------------------------------------

function pick(title, items, kindOfList = "rows") {
  const dialog = $("dialog"),
    list = $("dialog-list"),
    search = $("dialog-search");
  $("dialog-title").textContent = title;
  list.dataset.kind = kindOfList;
  search.value = "";
  return new Promise((resolve) => {
    const draw = () => {
      const q = search.value.trim().toLowerCase();
      const shown = items.filter((it) => !q || it.search.includes(q)).slice(0, 300);
      list.replaceChildren(
        ...(shown.length
          ? shown.map((it) => {
              const b = el("button", {
                type: "button",
                title: it.label,
                onclick: () => {
                  resolve(it.value);
                  dialog.close();
                },
              });
              if (it.icon) b.append(phIcon(it.icon));
              if (kindOfList === "rows")
                b.append(el("span", {}, it.label, el("small", { textContent: it.sub ?? "" })));
              return b;
            })
          : [
              el("div", {
                className: "ne-empty",
                textContent: items.length ? "Nothing matches." : "Nothing to choose from.",
              }),
            ])
      );
    };
    search.oninput = draw;
    dialog.onclose = () => resolve(null);
    draw();
    dialog.showModal();
    search.focus();
  });
}

const pickIcon = () =>
  pick(
    "Icon",
    ICONS.map((name) => ({ value: name, label: name, icon: name, search: name })),
    "icons"
  );

// Home Assistant's entities: kinds down the side, a search over all of them,
// and each row with what the entity says right now. `prefer` names the kinds
// the asking component is made for; they come first.
let catalogRequest = null;
let catalogLimit = 100;
// The optional registry request must never block a plain state search.
let groups = new Map(),
  hiddenEntities = new Set(),
  deviceNames = new Map(),
  deviceIds = new Map();
let areaRequest = 0;
async function registry(section) {
  const url = new URL(urls.entities, location.href);
  url.searchParams.set(section, "1");
  try {
    const response = await fetch(url);
    if (response.ok) return await response.json();
  } catch {
    // The state library remains usable even without registry access.
  }
  return {};
}
async function loadAreas() {
  const request = ++areaRequest;
  const [{ areas = [] }, { devices = [], hidden = [] }] = await Promise.all([
    registry("areas"),
    registry("devices"),
  ]);
  if (request !== areaRequest) return;
  const select = $("area"),
    before = select.value;
  groups = new Map();
  deviceNames = new Map();
  deviceIds = new Map();
  hiddenEntities = new Set(hidden);
  select.replaceChildren(new Option("All entities", ""));
  const available = new Set(ha.entities.map((e) => e.entity_id));
  for (const [label, entries] of [
    ["Areas", areas.map(([name, ids]) => [name, name, ids])],
    ["Devices", devices.map(([id, name, ids]) => ["device:" + id, name, ids])],
  ]) {
    const options = el("optgroup", { label });
    for (const [id, name, ids] of entries) {
      if (!ids.some((eid) => available.has(eid))) continue;
      if (label === "Devices")
        for (const eid of ids) {
          deviceNames.set(eid, name);
          deviceIds.set(eid, id);
        }
      groups.set(id, { name, area: label === "Areas", members: new Set(ids) });
      options.append(new Option(name, id));
    }
    if (options.children.length) select.append(options);
  }
  if (groups.has(before)) select.value = before;
  $("rooms").hidden = !groups.size || !ha.configured;
  if (!dragEntity && !dragRoom && !$("catalog").contains(document.activeElement)) drawCatalog();
}

// Prefer the actual HA category and hidden flag. On restricted connections
// only suppress common maintenance sensors. They stay searchable by ID.
function secondaryEntity(e) {
  return (
    e.diagnostic ||
    hiddenEntities.has(e.entity_id) ||
    e.domain === "update" ||
    (e.domain === "sensor" &&
      (["signal_strength", "data_rate"].includes(e.device_class) ||
        /_(?:rssi|linkquality|link_quality|uptime|last_seen|firmware_version)$/.test(e.entity_id)))
  );
}

function loadEntities(withAreas = false) {
  if (catalogRequest) return catalogRequest;
  $("refresh-entities").disabled = true;
  $("catalog").setAttribute("aria-busy", "true");
  if (!ha.entities.length) $("catalog-hint").textContent = "Loading Home Assistant…";
  catalogRequest = (async () => {
    try {
      const resp = await fetch(urls.entities, { credentials: "same-origin" });
      const next = await resp.json();
      if (!resp.ok || !Array.isArray(next.entities)) throw new Error();
      const reset = JSON.stringify(ha) !== JSON.stringify(next);
      ha = next;
      if (withAreas && ha.configured) loadAreas();
      if (!ha.configured) $("rooms").hidden = true;
      if ((reset || withAreas) && !dragEntity && !dragRoom) {
        const active = document.activeElement;
        if (!$("inspector").contains(active)) drawInspector();
        if (!$("treebox").contains(active)) drawTree();
        if (!$("catalog").contains(active)) drawCatalog();
      }
      if (
        root.dataset.fresh === "1" &&
        ha.configured &&
        !kids().length &&
        $("tabs").dataset.tab === "layers"
      )
        showLeftTab("home");
      root.dataset.fresh = "0";
    } catch {
      ha.error = "Home Assistant did not respond.";
      drawCatalog();
    } finally {
      updateAvailability();
      $("catalog").setAttribute("aria-busy", "false");
      $("refresh-entities").disabled = false;
      catalogRequest = null;
    }
  })();
  return catalogRequest;
}

function entityCaption(e) {
  return e.entity_id + " · " + (e.state ?? "Unknown") + (e.unit ? " " + e.unit : "");
}
function tileCaption(e) {
  const state =
    e.state === "unavailable"
      ? "Unavailable"
      : e.state === "unknown" || e.state == null
        ? "Unknown"
        : e.state + (e.unit ? " " + e.unit : "");
  const caption = e.domain === "light" && e.dimmable ? "Dimmer" : TYPES[typeFor(e)].name;
  return caption + " · " + state;
}
// Only the home shortcut curates the selection. Explicit area builds
// always honour the visible list, including individually chosen sensors.
const homeOrder = [
  "light",
  "switch",
  "fan",
  "cover",
  "climate",
  "media_player",
  "lock",
  "scene",
  "vacuum",
  "humidifier",
  "water_heater",
  "weather",
  "binary_sensor",
  "sensor",
];
function homeRooms(entities) {
  const available = new Map(
    entities
      .filter((e) => homeOrder.includes(e.domain) && !["unknown", "unavailable"].includes(e.state))
      .map((e) => [e.entity_id, e])
  );
  const rooms = [];
  for (const { area, name, members } of groups.values()) {
    if (!area) continue;
    const things = [];
    for (const id of members) {
      const e = available.get(id);
      if (!e) continue;
      things.push(e);
      available.delete(id);
    }
    if (!things.length) continue;
    things.sort((a, b) => homeOrder.indexOf(a.domain) - homeOrder.indexOf(b.domain));
    // Only fold readings when a device has one unambiguous primary control.
    const devices = new Map();
    for (const e of things) {
      const device = deviceIds.get(e.entity_id);
      if (!device) continue;
      if (!devices.has(device)) devices.set(device, []);
      devices.get(device).push(e);
    }
    const folded = new Set(),
      related = new Map();
    if (doc.touches === "auto")
      for (const entries of devices.values()) {
        const controls = entries.filter((e) => !["sensor", "binary_sensor"].includes(e.domain));
        if (controls.length !== 1 || !["switch", "lock"].includes(controls[0].domain)) continue;
        const readings = entries.filter((e) => e !== controls[0]).slice(0, 2);
        if (!readings.length) continue;
        for (const e of readings) folded.add(e);
        related.set(
          controls[0],
          readings.map((e) => ({ entity: e.entity_id }))
        );
      }
    rooms.push({
      name,
      things: things
        .filter((e) => !folded.has(e))
        .map((e) => (related.has(e) ? { ...e, related: related.get(e) } : e)),
    });
  }
  return rooms;
}

function drawCatalog() {
  const list = $("catalog");
  const q = $("find").value.trim().toLowerCase();
  const group = groups.get($("area").value);
  const matches = ha.entities.filter(
    (e) =>
      (!group || group.members.has(e.entity_id)) &&
      (e.name + " " + e.entity_id + " " + (deviceNames.get(e.entity_id) ?? ""))
        .toLowerCase()
        .includes(q)
  );
  const filtered = matches.filter((e) => !secondaryEntity(e));
  const extra = matches.length - filtered.length;
  $("diagnostics").hidden = !extra || !!ha.error || !!q;
  $("extra-label").textContent = "Show hidden entities (" + extra + ")";
  const results = q || $("show-extra").checked ? matches : filtered;
  // Only the visible selection is added. Unknown integrations remain available individually.
  const tiles = results.filter((e) => Object.hasOwn(DOMAIN_TYPE, e.domain));
  const home = $("build-home");
  const rooms = !group && !q && !ha.error && ha.configured ? homeRooms(filtered) : [];
  home.hidden = !rooms.length;
  home.textContent = "Build home · " + rooms.length + (rooms.length === 1 ? " room" : " rooms");
  home.title =
    "Add suggested controls by area. Skip hidden and unavailable entities. Undo together.";
  home.onclick = () => {
    const current = homeRooms(filtered);
    if (current.length) addRooms(current, true, true);
  };
  const build = $("build-room");
  build.hidden = !group || !tiles.length || !!ha.error || !ha.configured;
  build.replaceChildren(
    phIcon("dots-six-vertical"),
    "Create page · " + tiles.length + (tiles.length === 1 ? " tile" : " tiles")
  );
  build.onclick = () => addRoom(group.name, tiles, true);
  build.draggable = true;
  build.title = "Drag onto the screen to preview a fitted layout, or click to create a page.";
  build.ondragstart = (e) => {
    if (build.hidden || tryIt) return e.preventDefault();
    dragRoom = { name: group.name, things: tiles };
    root.dataset.inserting = "room";
    e.dataTransfer.setData("text/plain", group.name);
    e.dataTransfer.effectAllowed = "copy";
  };
  build.ondragend = endInsert;
  const hint = $("catalog-hint");
  hint.classList.toggle("ne-placement-hint", !!(results.length && !ha.error && ha.configured));
  hint.textContent =
    ha.error ??
    (!ha.configured
      ? "Connect Home Assistant in Settings → Widgets → Home Assistant Core."
      : results.length
        ? !build.hidden
          ? "Drag the group onto the screen for a fitted layout, or click to add a page with room to edit."
          : "Drop onto a tile to replace it or an empty cell to add."
        : extra
          ? "Only hidden entities match."
          : q || group
            ? "No matches."
            : "Home Assistant returned no entities.");
  const top = list.scrollTop;
  list.replaceChildren();
  if (ha.error) return;
  let domain;
  for (const entity of results.slice(0, catalogLimit)) {
    if (domain !== entity.domain) {
      domain = entity.domain;
      list.append(el("h3", { textContent: domainName(domain) }));
    }
    const type = typeFor(entity);
    const row = el(
      "button",
      {
        type: "button",
        className: "ne-catalog-row",
        title: entity.entity_id,
        draggable: true,
        onclick: () => addNode(type, null, entity),
      },
      phIcon(domainIcon(domain)),
      el(
        "span",
        { className: "ne-ha-name" },
        entity.name,
        el("small", {
          textContent: tileCaption(entity),
        })
      ),
      phIcon("plus")
    );
    row.dataset.state = entity.state;
    row.ondragstart = (e) => {
      dragType = type;
      root.dataset.inserting = "1";
      dragEntity = entity;
      e.dataTransfer.effectAllowed = "copy";
      e.dataTransfer.setData("text/plain", entity.entity_id);
    };
    row.ondragend = endInsert;
    list.append(row);
  }
  if (results.length > catalogLimit)
    list.append(
      el("button", {
        type: "button",
        className: "pbtn",
        textContent: "Show more results",
        onclick: () => {
          const first = catalogLimit;
          catalogLimit += 100;
          drawCatalog();
          list.querySelectorAll(".ne-catalog-row")[first]?.focus();
        },
      })
    );
  list.scrollTop = top;
}
$("home").onclick = () => {
  showLeftTab("home");
  drawCatalog();
  if (!matchMedia("(max-width: 900px)").matches) $("find").focus();
};
$("components").onclick = () => showLeftTab("add");
$("refresh-entities").onclick = () => loadEntities(true);
$("show-extra").onchange =
  $("area").onchange =
  $("find").oninput =
    () => {
      catalogLimit = 100;
      drawCatalog();
      $("catalog").scrollTop = 0;
    };

const LIT = new Set(["on", "open", "playing", "home", "unlocked", "heat", "cool", "cleaning"]);
function pickEntity(prefer = null, title = "Home Assistant", { accept, multiple = false } = {}) {
  if (catalogRequest && !ha.entities.length)
    return catalogRequest.then(() => pickEntity(prefer, title, { accept, multiple }));
  if (ha.error) {
    showLeftTab("home");
    status(ha.error + " Retry in the Home Assistant list.");
    return Promise.resolve(null);
  }
  if (!ha.configured) {
    showLeftTab("home");
    status("Home Assistant is not set up on this server (Settings, Widgets, Home Assistant Core).");
    return Promise.resolve(null);
  }
  const dialog = $("ha"),
    rail = $("ha-rail"),
    list = $("ha-list"),
    search = $("ha-search");
  $("ha-title").textContent = title;
  search.value = "";
  let domain = "",
    limit = 400;
  const selected = new Map();
  const apply = $("ha-apply");
  apply.hidden = !multiple;
  apply.disabled = true;
  apply.textContent = "Select controls";
  const rank = (d) => (prefer?.includes(d) ? 0 : d in DOMAIN_TYPE ? 1 : 2);
  return new Promise((resolve) => {
    const done = (value) => {
      resolve(value);
      dialog.close();
    };
    apply.onclick = () => done([...selected.values()]);
    const row = (e) => {
      const said = e.state == null ? "" : String(e.state).replace(/_/g, " ");
      const state = el("span", {
        className: "ne-ha-state",
        textContent: said + (e.unit ? " " + e.unit : ""),
      });
      state.dataset.lit = LIT.has(e.state) ? "1" : "0";
      const button = el(
        "button",
        {
          type: "button",
          className: "ne-ha-row",
          title: e.entity_id,
          onclick: () => {
            if (!multiple) return done(e);
            if (selected.has(e.entity_id)) selected.delete(e.entity_id);
            else selected.set(e.entity_id, e);
            button.setAttribute("aria-pressed", String(selected.has(e.entity_id)));
            apply.disabled = !selected.size;
            apply.textContent = selected.size
              ? "Add selected (" + selected.size + ")"
              : "Select controls";
          },
        },
        el("span", { className: "ne-ha-ico" }, phIcon(domainIcon(e.domain))),
        el("span", { className: "ne-ha-name" }, e.name, el("small", { textContent: e.entity_id })),
        state
      );
      if (multiple) button.setAttribute("aria-pressed", String(selected.has(e.entity_id)));
      return button;
    };
    const draw = () => {
      const q = search.value.trim().toLowerCase();
      const found = ha.entities.filter(
        (e) =>
          (!accept || accept(e)) && (!q || `${e.name} ${e.entity_id}`.toLowerCase().includes(q))
      );
      const counts = new Map();
      for (const e of found) counts.set(e.domain, (counts.get(e.domain) ?? 0) + 1);
      const kinds = [...counts.keys()].sort(
        (a, b) => rank(a) - rank(b) || domainName(a).localeCompare(domainName(b))
      );
      if (domain && !counts.has(domain)) domain = "";
      const tab = (d, label, count, icon) => {
        const b = el(
          "button",
          {
            type: "button",
            onclick: () => {
              domain = d;
              draw();
              list.scrollTop = 0;
            },
          },
          phIcon(icon),
          el("span", { textContent: label }),
          el("small", { textContent: count })
        );
        if (d === domain) b.setAttribute("aria-current", "true");
        if (d && prefer?.includes(d)) b.dataset.suits = "1";
        return b;
      };
      rail.replaceChildren(
        tab("", "Everything", found.length, "squares-four"),
        ...kinds.map((d) => tab(d, domainName(d), counts.get(d), domainIcon(d)))
      );
      const parts = [];
      let shown = 0;
      for (const d of domain ? [domain] : kinds) {
        if (shown >= limit) break;
        const rows = found.filter((e) => e.domain === d).slice(0, limit - shown);
        shown += rows.length;
        const as = prefer || d === "sensor" ? "" : TYPES[typeFor(rows[0])]?.name;
        parts.push(
          el(
            "h3",
            {},
            domainName(d),
            el("small", { textContent: as ? `added as ${as.toLowerCase()}` : "" })
          ),
          ...rows.map(row)
        );
      }
      if (shown < (domain ? counts.get(domain) : found.length))
        parts.push(
          el("button", {
            type: "button",
            className: "pbtn",
            textContent: "Show more results",
            onclick: () => {
              limit += 400;
              draw();
              list.querySelectorAll(".ne-ha-row")[shown]?.focus();
            },
          })
        );
      if (!parts.length)
        parts.push(
          el("div", {
            className: "ne-empty",
            textContent: ha.entities.length
              ? "Nothing matches."
              : "Home Assistant has nothing to show.",
          })
        );
      list.replaceChildren(...parts);
    };
    search.oninput = () => {
      limit = 400;
      draw();
      list.scrollTop = 0;
    };
    // Enter takes the first row: the form would otherwise close on it.
    search.onkeydown = (e) => {
      if (e.key !== "Enter") return;
      e.preventDefault();
      list.querySelector(".ne-ha-row")?.click();
    };
    // Closed without a choice. The word that it closed comes a moment
    // after it has: when one choice follows another (a doorbell asks three),
    // the word of the last closing arrives with the picker open again, and
    // is not about this one.
    dialog.onclose = () => {
      if (!dialog.open) resolve(null);
    };
    draw();
    dialog.showModal();
    search.focus();
  });
}

// What Tesserae renders itself and a native screen shows as a picture: a
// dashboard, or one widget.
let tesserae = null;
async function pickTesserae(title = "A dashboard or widget") {
  try {
    tesserae ??= await (await fetch(urls.tesserae, { credentials: "same-origin" })).json();
  } catch {
    status("Could not list the dashboards and widgets.");
    return null;
  }
  const items = [
    ...(tesserae.pages ?? []).map((p) => ({
      value: { of: { page: p.id }, name: p.name },
      label: p.name,
      sub: "Dashboard",
      icon: "squares-four",
      search: `${p.name} dashboard`.toLowerCase(),
    })),
    ...(tesserae.widgets ?? []).map((w) => {
      const label = [w.family, w.item].filter(Boolean).join(" · ");
      return {
        value: { of: { widget: w.id }, name: w.item || w.family },
        label,
        sub: w.desc || "Widget",
        icon: String(w.icon ?? "").replace(/^ph-/, "") || "squares-four",
        search: `${label} ${w.desc ?? ""}`.toLowerCase(),
      };
    }),
  ];
  return pick(title, items);
}
function matchesGlass(face) {
  return (
    (face.glass.includes(["lcd", "ink4", "ink2", "ink6", "ink16"][kind]) ||
      (kind === 4 && face.glass.includes("ink4"))) &&
    (!face.pixels || (W >= face.pixels[0] && H >= face.pixels[1]))
  );
}

function looksFor(face) {
  return tesserae.native.filter(
    (f) =>
      f.widget === face.widget &&
      f.kind === face.kind &&
      f.variant &&
      matchesGlass(f) &&
      f.min.every((size, i) => size === face.min[i]) &&
      JSON.stringify(f.pixels) === JSON.stringify(face.pixels)
  );
}

let readings = {};
let loadingFaces;
function faceInspector(part) {
  if (!part?.id || !Object.keys(doc.sources).some((k) => k.startsWith(part.id + "_nw_"))) return [];
  if (!tesserae) {
    loadingFaces ??= fetch(urls.tesserae)
      .then((r) => r.json())
      .then((result) => {
        tesserae = result;
        drawInspector();
      })
      .catch(() => {
        loadingFaces = null;
        status("Could not read widget settings.");
      });
    return [];
  }
  const placed = facesUI.placedFace(part, doc.sources, tesserae.native);
  if (!placed) return [];
  const { face, values } = placed;
  if (!face)
    return [
      el("p", {
        className: "ne-hint",
        textContent: "The original widget face is unavailable. Its drawing has been kept.",
      }),
    ];
  const line = el("p", { className: "ne-reading", role: "status" });
  line.dataset.reading = part.id;
  facesUI.report(line, readings[part.id]);
  const panel = el(
    "section",
    { className: "ne-face-panel" },
    el("h3", {}, face.name === doc.pages[page].title ? "Widget settings" : face.name),
    line
  );
  if (!matchesGlass(face)) {
    panel.append(
      el("p", { className: "ne-hint", textContent: "This look does not fit the selected screen." })
    );
    return [panel];
  }
  const swap = (next) =>
    change(() => {
      const keep = {};
      for (const k of [
        "at",
        "span",
        "x",
        "y",
        "w",
        "h",
        "anchor",
        "action",
        "opens",
        "hold",
        "show_if",
        "hidden",
        "label",
      ])
        if (Object.hasOwn(part, k)) keep[k] = part[k];
      for (const [key] of placed.fields) delete doc.sources[key];
      const replacement = copyPart(next.root, facesUI.configure(next, values), part.id);
      for (const k of Object.keys(part)) delete part[k];
      Object.assign(part, replacement, keep);
    });
  const edit = (name, value) =>
    change(() => {
      facesUI.writeSetting(placed, name, value);
      if (name === "radius_km") facesUI.fitRange(part, face, value);
    });
  const form = facesUI.controls(face, values, looksFor(face), swap, edit);
  if (form.childElementCount) panel.append(form);
  return [panel];
}

function setupFace(face) {
  const looks = looksFor(face);
  if (!face.settings.length && looks.length < 2) return { face, values: {} };
  const dialog = $("face-dialog"),
    form = dialog.querySelector("form"),
    line = $("face-reading");
  const values = {};
  const fixed = Object.values(face.sources)[0];
  for (const option of face.settings) {
    const fallback =
      option.type === "location_search" ? (tesserae.location ?? option.default) : option.default;
    const value = (fixed?.picture ?? fixed)?.options?.[option.name] ?? fallback;
    if (value != null && value !== "") values[option.name] = value;
  }
  let timer,
    seq = 0;
  function check() {
    clearTimeout(timer);
    const turn = ++seq;
    if (!form.matches(":valid")) {
      line.dataset.state = "waiting";
      line.textContent = "Complete the required settings to check for a reading.";
      return;
    }
    facesUI.report(line);
    timer = setTimeout(async () => {
      try {
        const response = await fetch(urls.preview, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ sources: facesUI.configure(face, values).sources }),
        });
        const result = await response.json();
        if (seq === turn) facesUI.report(line, result.readings?.face ?? { state: "error" });
      } catch {
        if (seq === turn)
          facesUI.report(line, { state: "error", reason: "Could not check for a reading." });
      }
    }, 350);
  }
  $("face-title").textContent = face.name;
  $("face-submit").textContent = face.kind === "page" ? "Add page" : "Add card";
  const fields = facesUI.controls(
    face,
    values,
    looks,
    (next) => {
      face = next;
      check();
    },
    (name, v) => {
      if (v === undefined) delete values[name];
      else values[name] = v;
      check();
    }
  );
  $("face-fields").replaceChildren(fields);
  form.oninput = (event) => {
    // Do not probe the previous address while a new one is being typed.
    if (event.target.matches('input[type="text"],textarea,input[type="number"]')) {
      clearTimeout(timer);
      seq++;
      line.dataset.state = "waiting";
      line.textContent = event.target.hasAttribute("data-location-display")
        ? "Choose a result or press Enter after typing coordinates."
        : "Finish editing to check for a reading.";
    }
  };
  $("face-cancel").onclick = () => dialog.close("cancel");
  form.onsubmit = (e) => {
    e.preventDefault();
    // Enter can submit a text field before it loses focus.
    const active = document.activeElement;
    if (form.contains(active) && active.matches("input, textarea")) active.blur();
    if (form.reportValidity()) dialog.close("add");
  };
  dialog.returnValue = "";
  dialog.showModal();
  fields.querySelector("input,select,textarea")?.focus();
  check();
  return new Promise((resolve) => {
    dialog.onclose = () => {
      clearTimeout(timer);
      seq++;
      $("face-fields").replaceChildren();
      form.oninput = null;
      form.onsubmit = null;
      dialog.onclose = null;
      resolve(dialog.returnValue === "add" ? { face, values } : null);
    };
  });
}

// A face is a normal box once placed. Pick the largest page that fits,
// or the smallest vacant rectangle that can hold a card without clipping.
async function addNative(pagesOnly = false) {
  let faces;
  try {
    const response = await fetch(urls.tesserae, { credentials: "same-origin" });
    tesserae = await response.json();
    faces = tesserae.native;
  } catch {
    return status("Could not list native widgets.");
  }
  const choices = new Map();
  const g = grid(),
    room = rect(-1);
  for (const face of faces ?? []) {
    if (!matchesGlass(face)) continue;
    const [w, h] = face.min;
    const whole = face.kind === "page";
    let at, span;
    if (whole) {
      if (w > designPx(W) || h > designPx(H) - (doc.dots === false ? 0 : 18)) continue;
    } else {
      if (pagesOnly || !room || !g) continue;
      const gap = g.gap ?? 14;
      span = [
        Math.ceil(((w + gap) * g.cols) / (designPx(room.w) + gap)),
        Math.ceil(((h + gap) * g.rows) / (designPx(room.h) + gap)),
      ];
      at = firstFree(...span);
      if (!at) continue;
    }
    const key = [face.widget, face.kind, face.variant].join("/");
    const area = face.pixels ? 1e8 + face.pixels[0] * face.pixels[1] : w * h;
    if ((choices.get(key)?.area ?? 0) >= area) continue;
    choices.set(key, {
      area,
      label: face.variant ? face.name + " · " + face.variant : face.name,
      icon: whole ? "rectangle" : "squares-four",
      sub: whole ? "New page" : "Card · " + span.join(" × ") + " cells",
      search: [face.name, face.kind, face.variant].join(" ").toLowerCase(),
      value: { face, at, span },
    });
  }
  if (!choices.size) return status("No installed native widgets fit this glass and layout.");
  const picked = await pick("Native widgets", [...choices.values()]);
  if (!picked) return;
  const { at, span } = picked;
  const configured = await setupFace(picked.face);
  if (!configured) return;
  const { face, values } = configured;
  change(() => {
    const part = copyPart(face.root, facesUI.configure(face, values));
    facesUI.fitRange(part, face, values.radius_km);
    if (face.kind === "page") {
      openNewPage({ id: freshPageId("page" + part.id), title: face.name, pad: 0, root: part });
    } else {
      g.children.push({ ...part, at, span });
      sel = g.children.length - 1;
      deep = null;
    }
  });
  showLeftTab("layers");
}
$("native-add").onclick = () => addNative();

// A widget's own data, as a value: choose the widget, then one of the paths
// into what it fetches. Returns { widget, name, field, type, sub } or null.
async function pickWidgetField() {
  try {
    tesserae ??= await (await fetch(urls.tesserae, { credentials: "same-origin" })).json();
  } catch {
    status("Could not list the widgets.");
    return null;
  }
  const widget = await pick(
    "A widget's data",
    (tesserae.widgets ?? []).map((w) => {
      const label = [w.family, w.item].filter(Boolean).join(" · ");
      return {
        value: { id: w.id, name: w.item || w.family },
        label,
        sub: w.desc || "Widget",
        icon: String(w.icon ?? "").replace(/^ph-/, "") || "squares-four",
        search: `${label} ${w.desc ?? ""}`.toLowerCase(),
      };
    })
  );
  if (!widget) return null;
  status("Asking the widget for its data…");
  let got;
  try {
    got = await (
      await fetch(urls.widgetData, {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ widget: widget.id }),
      })
    ).json();
  } catch {
    got = null;
  }
  if (!got?.ok || !got.fields?.length) {
    status(
      got?.reason ? `The widget has no data: ${got.reason}` : "The widget has no data to offer."
    );
    return null;
  }
  status(
    got.data_source === "sample"
      ? "This widget is not set up, so these are its sample values."
      : got.data_source === "error"
        ? `The widget reports a problem: ${got.reason ?? ""}`
        : ""
  );
  // A list of things is offered once, as a list; its items' own fields say what a row shows.
  const lists = got.fields.filter((f) => f.type === "object[]").map((f) => f.path);
  const fields = got.fields.filter((f) => !lists.some((l) => f.path.startsWith(l + "[]")));
  const icons = {
    int: "hash",
    float: "hash",
    str: "text-t",
    bool: "toggle-right",
    array: "chart-line",
  };
  const field = await pick(
    `${widget.name}: which value`,
    fields.map((f) => ({
      value: f,
      label: f.path,
      sub:
        f.type === "object[]"
          ? `a list of ${f.len}`
          : f.type === "array"
            ? `${f.len} values: ${JSON.stringify(f.sample ?? []).slice(0, 40)}`
            : `${f.type} · ${String(f.sample ?? "").slice(0, 44)}`,
      icon: f.type === "object[]" ? "list-bullets" : (icons[f.type] ?? "circle-dashed"),
      search: f.path.toLowerCase(),
    }))
  );
  if (!field) return null;
  const sub = got.fields
    .filter((f) => f.path.startsWith(field.path + "[]."))
    .map((f) => ({ ...f, name: f.path.slice(field.path.length + 3) }));
  return { widget: widget.id, name: widget.name, field: field.path, type: field.type, sub };
}

// The component a value of that kind is best shown as.
const typeForField = (chosen) =>
  chosen.type === "object[]"
    ? "list"
    : chosen.type === "array"
      ? "chart"
      : ["int", "float"].includes(chosen.type)
        ? "value"
        : "state";

// Have a component show a widget's value.
function showWidget(node, chosen) {
  wire(node, null);
  const source = { widget: chosen.widget, field: chosen.field, every: 300 };
  const words = chosen.field.split(/[.[\]]+/).filter(Boolean);
  if (!node.label || node.label === TYPES[node.type]?.node.label)
    node.label = `${chosen.name} ${words[words.length - 1] ?? ""}`.trim();
  if (node.type === "list") {
    // The row's text is the item's most title-like field, its detail the next.
    const strings = chosen.sub.filter((f) => f.type === "str"),
      rank = (f) => {
        const at = ["title", "text", "name", "summary", "headline"].indexOf(f.name);
        return at < 0 ? 9 : at;
      };
    const text = [...strings].sort((a, b) => rank(a) - rank(b))[0] ?? chosen.sub[0];
    const detail = chosen.sub.find((f) => f !== text && !/url|id|thumb|image/.test(f.name));
    if (text) source.rows = { text: text.name, ...(detail ? { detail: detail.name } : {}) };
    doc.sources[node.bind] = source;
  } else if (node.type === "chart") {
    // A row of numbers is the line itself; there is no single figure over it.
    doc.sources[node.history] = source;
    delete doc.data[node.bind];
    delete node.bind;
  } else doc.sources[node.bind] = source;
  node.widget = chosen.widget;
}

const pictureName = (of) =>
  !of
    ? null
    : of.page
      ? (tesserae?.pages?.find((p) => p.id === of.page)?.name ?? "A dashboard")
      : of.widget
        ? (tesserae?.widgets?.find((w) => w.id === of.widget)?.item ?? of.widget)
        : null;

// ---- the panel ------------------------------------------------------------------

const field = (label, control) => el("label", { className: "ne-field" }, label, control);

async function pushHeld(key, value) {
  doc.data[key] = value;
  setPreview(key, value);
  writeJson();
  await fetch(urls.values, {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ [key]: value }),
  });
}

function heldInput(key) {
  const value = doc.data[key];
  if (typeof value === "boolean")
    return el("input", {
      type: "checkbox",
      checked: value,
      onchange: (e) => pushHeld(key, e.target.checked),
    });
  if (typeof value === "number")
    return el("input", {
      type: "number",
      step: "any",
      value,
      onchange: (e) => pushHeld(key, Number(e.target.value)),
    });
  if (typeof value === "string")
    return el("input", { type: "text", value, onchange: (e) => pushHeld(key, e.target.value) });
  return null; // a list or a history: under Scene JSON
}

function suggestReplacement(node) {
  const [domain, id] = node.entity.split(".");
  const words = (text) =>
    String(text)
      .toLowerCase()
      .split(/[^a-z0-9]+/)
      .filter((s) => s.length > 1);
  const tokens = new Set(words(id + " " + (node.label ?? "")));
  const candidates = ha.entities.filter(
    (e) =>
      e.domain === domain &&
      e.entity_id !== node.entity &&
      !secondaryEntity(e) &&
      !["unavailable", "unknown"].includes(e.state) &&
      accepts(node.type, e)
  );
  const score = (e) =>
    [...new Set(words(e.entity_id.split(".")[1] + " " + e.name))].filter((w) => tokens.has(w))
      .length;
  candidates.sort((a, b) => score(b) - score(a));
  return candidates.length === 1 ||
    (candidates.length > 1 && score(candidates[0]) > score(candidates[1]))
    ? candidates[0]
    : null;
}

function drawInspector() {
  if (deep && !nodeAt(deep)) deep = null;
  const box = $("inspector"),
    path = deep ?? [sel],
    parent = deep ? nodeAt(deep.slice(0, -1)) : grid(),
    host = deep ? nodeAt(deep) : kids()[sel];
  // A stack is worked on through the tile of it that is picked.
  const node = !deep && host?.type === "stack" ? host.children[peekOf(host)] : host;
  const duplicate = $("duplicate");
  duplicate.hidden = !!deep || tryIt || isSheet(doc.pages[page]);
  const label =
    selection().length > 1 ? "Duplicate tiles" : host ? "Duplicate tile" : "Duplicate page";
  duplicate.title = label + " (⌘/Ctrl+D)";
  duplicate.setAttribute("aria-label", label);
  if (selection().length > 1) {
    inspTitle(selection().length + " tiles", "selection");
    return box.replaceChildren(
      el("p", {
        className: "ne-hint",
        textContent:
          "Shift-click to change the selection. Use the arrow keys to move these tiles together.",
      }),
      ...selection().map((i) =>
        el("div", { className: "ne-entity" }, phIcon(layerIcon(kids()[i])), describe(kids()[i]))
      )
    );
  }
  if (host && !node) return box.replaceChildren(stackSection(host));
  if (!node && isSheet(doc.pages[page])) {
    // A page a hold opens is the server's making: there is nothing here to set.
    const here = doc.pages[page];
    const from = doc.pages.findIndex((p) =>
      (p.root?.children ?? []).some((n) => n.hold?.opens === here.id)
    );
    inspTitle(here.title ?? "Page", "opens on a hold");
    return box.replaceChildren(
      el("strong", { className: "ne-sheet-name", textContent: here.title ?? "" }),
      el("p", {
        className: "ne-empty",
        textContent:
          "This page opens when a finger stays on its tile. It is worked out from what the device can do, and made again on each save, so it is not changed here. To have something else on a hold, pick the tile and choose under “A hold”.",
      }),
      el(
        "button",
        {
          type: "button",
          className: "btn",
          onclick: () => {
            page = Math.max(0, from);
            sel = -1;
            deep = null;
            refresh();
          },
        },
        phIcon("arrow-left"),
        " Back to its tile"
      )
    );
  }
  if (!node) {
    const here = doc.pages[page];
    inspTitle(pageName(here, page), opensFromTap(here) ? "opens from a tap" : "page");
    const parts = [
      field(
        "Name",
        el("input", {
          type: "text",
          value: here.title ?? "",
          placeholder: pageName(here, page),
          onchange: (e) =>
            change(() => {
              if (e.target.value) here.title = e.target.value;
              else delete here.title;
            }),
        })
      ),
    ];
    // Behind the cards: a dashboard or a widget, drawn by Tesserae as a picture.
    const backKey = "bg_" + here.id,
      back = doc.sources[here.background]?.picture;
    parts.push(
      field(
        "Behind the cards",
        el(
          "button",
          {
            type: "button",
            className: "ne-entity",
            onclick: async () => {
              const chosen = await pickTesserae("Behind the cards");
              if (chosen)
                change(() => {
                  here.background = backKey;
                  doc.sources[backKey] = { picture: chosen.of, every: 300 };
                });
            },
          },
          phIcon("image"),
          el(
            "span",
            {},
            back ? pictureName(back) : "Nothing",
            el("small", {
              textContent: back ? "drawn by Tesserae" : "choose a dashboard or a widget",
            })
          )
        )
      )
    );
    if (here.background)
      parts.push(
        el("button", {
          type: "button",
          className: "btn",
          textContent: "Nothing behind the cards",
          onclick: () =>
            change(() => {
              delete doc.sources[here.background];
              delete here.background;
            }),
        })
      );
    if (opensFromTap(here)) {
      const from = openers(here);
      parts.push(
        el(
          "p",
          { className: "ne-says" },
          from.length
            ? "No swipe lands on this page. It opens from:"
            : "No swipe lands on this page, and nothing opens it yet. Pick a part on another page and choose this one under Touch."
        ),
        ...from.map((o) =>
          el("button", {
            type: "button",
            className: "ne-link",
            textContent: o.says,
            onclick: () => goToPage(o.page),
          })
        )
      );
    }
    if (page > 0 || here.detail)
      parts.push(
        el(
          "label",
          {
            className: "ne-check",
            title:
              "Not among the pages a swipe turns to: a card opens it, and it has a way back at the top.",
          },
          el("input", {
            type: "checkbox",
            checked: Boolean(here.detail),
            onchange: (e) =>
              change(() => {
                if (e.target.checked) here.detail = true;
                else {
                  delete here.detail;
                  for (const p of doc.pages)
                    for (const n of p.root?.children ?? []) if (n.opens === here.id) delete n.opens;
                }
              }),
          }),
          " Opened from a card"
        )
      );
    parts.push(
      el("p", {
        className: "ne-empty",
        textContent: isSheet(here)
          ? "This page opens when a finger stays on its tile. It is worked out from what the device can do and made again on each save, so changes here do not last."
          : "Select a component to change it, or add one from the left.",
      })
    );
    if (!isSheet(here)) parts.push(...touchParts());
    if (doc.pages.filter((p) => !isSheet(p)).length > 1)
      parts.push(
        el("hr"),
        el("button", {
          type: "button",
          className: "btn ne-remove",
          textContent: "Delete this page",
          onclick: () =>
            change(() => {
              for (const p of doc.pages.splice(page, 1)) {
                if (p.root?.id) forget(p.root.id);
                for (const n of p.root?.children ?? []) if (n.id) forget(n.id);
                delete doc.sources["bg_" + p.id];
                for (const q of doc.pages)
                  for (const n of q.root?.children ?? []) if (n.opens === p.id) delete n.opens;
              }
              page = Math.max(0, page - 1);
            }),
        })
      );
    if (grid())
      parts.push(
        ex(
          el(
            "button",
            {
              type: "button",
              className: "btn",
              title:
                "Every component keeps its place, and can then be dragged and sized freely, by the pixel. The columns and rows no longer apply to this page.",
              onclick: freeThePage,
            },
            phIcon("arrows-out-cardinal"),
            " Arrange this page freely"
          )
        )
      );
    const made = [...faceInspector(here.root), ...grouped(parts, "Page")];
    if (isFree(rootNode()))
      made.push(ex(sec("inside", "Add to this page", freeAdders([]).slice(1))));
    box.replaceChildren(...made);
    return;
  }
  // ---- a part of the page: one inspector, wherever it stands -----------------
  // The same sections for a tile in the grid, a tile in a stack and a part
  // drawn freely: what it shows, how it looks, what a touch does, where it sits.
  const onGrid = !deep,
    inStack = host !== node,
    T = TYPES[node.type] ?? null;
  // A tile is wired by its id: what it shows and what a tap does are worked out
  // from the thing it is given. A part with no id says both for itself.
  const tile = Boolean(T && (node.id || !PART_FIELDS[node.type])) && !T.alone;
  const fields = tile
    ? [
        ...(node.type === "image" ? PART_FIELDS.image.filter((f) => f.prop !== "frame") : []),
        ...(T.fields ?? []),
      ]
    : (PART_FIELDS[node.type] ?? []);
  const set = (prop, value) =>
    change(() => {
      if (value === "" || value === undefined || Number.isNaN(value)) delete node[prop];
      else node[prop] = value;
    });
  const entity = ha.entities.find((e) => e.entity_id === node.entity);
  const picture = node.type === "image" ? doc.sources[node.bind]?.picture : null;
  const others = doc.pages.filter((p, i) => i !== page && !isSheet(p) && p.id);
  // A tap area is only its touch and its place: the rest of what a box can
  // say is kept for an expert.
  const bare = isTapArea(node),
    plain = (made) => (bare ? ex(made) : made);
  inspTitle(
    node.label || entity?.name || (picture && pictureWord(node)) || kindName(node),
    inStack ? `${kindName(node)}, in a stack` : kindName(node)
  );
  const sections = [];
  if (deep) {
    // The way back out: the page, and every box this one is in.
    const crumbs = el("div", { className: "ne-crumbs" });
    crumbs.append(
      el("button", { type: "button", textContent: "Page", onclick: () => pickDeep(null) })
    );
    path.forEach((_, i) => {
      const upTo = path.slice(0, i + 1);
      crumbs.append(
        " › ",
        el("button", {
          type: "button",
          textContent: kindName(nodeAt(upTo)),
          disabled: i === path.length - 1,
          onclick: () => pickDeep(upTo),
        })
      );
    });
    sections.push(crumbs);
  }
  if (inStack) sections.push(stackSection(host));
  // A tap on text or artwork inside a face still selects its settings.
  const owner = deep
    ? [...deep.map((_, i) => nodeAt(deep.slice(0, i + 1))).reverse(), rootNode()].find(
        (n) => n?.id && Object.keys(doc.sources).some((k) => k.startsWith(n.id + "_nw_"))
      )
    : node;
  sections.push(...faceInspector(owner));
  sections.push(...partWarnings(deep ?? (inStack ? [sel, peekOf(host)] : [sel])));

  const numberInput = (prop, fallback) =>
    el("input", {
      type: "number",
      step: "any",
      value: typeof node[prop] === "number" ? node[prop] : "",
      placeholder: node[prop] ?? fallback ?? "",
      onchange: (e) => set(prop, e.target.value === "" ? "" : Number(e.target.value)),
    });
  const textInput = (prop, placeholder = "") =>
    el("input", {
      type: "text",
      value: node[prop] ?? "",
      placeholder,
      onchange: (e) => {
        const v = e.target.value;
        set(prop, prop === "radius" && v !== "" && !Number.isNaN(Number(v)) ? Number(v) : v);
      },
    });
  const iconButton = () =>
    el(
      "button",
      {
        type: "button",
        className: "ne-iconbtn",
        onclick: async () => {
          const name = await pickIcon();
          if (name) set("icon", name);
        },
      },
      phIcon(node.icon ?? "circle-dashed"),
      node.icon ?? "None"
    );
  // One field of a part, as its row in the inspector.
  const control = (f) => {
    if (f.kind === "flag")
      return el(
        "label",
        { className: "ne-check" },
        el("input", {
          type: "checkbox",
          checked: Boolean(node[f.prop] ?? f.fallback),
          onchange: (e) => set(f.prop, e.target.checked === f.fallback ? "" : e.target.checked),
        }),
        " " + f.label
      );
    if (f.prop === "icon") return field(f.label, iconButton());
    if (f.kind === "choice") {
      const select = el(
        "select",
        { onchange: (e) => set(f.prop, e.target.value) },
        ...f.options.map(([value, label]) => el("option", { value, textContent: label }))
      );
      select.value = node[f.prop] ?? f.options[0][0];
      return field(f.label, select);
    }
    if (f.kind === "number") return field(f.label, numberInput(f.prop, f.fallback));
    if (f.kind === "color") {
      const hex = /^#[0-9a-f]{6}$/i.test(node[f.prop] ?? "") ? node[f.prop] : "#000000";
      return field(
        f.label,
        el(
          "span",
          { className: "ne-colour" },
          el("input", { type: "color", value: hex, onchange: (e) => set(f.prop, e.target.value) }),
          el("input", {
            type: "text",
            value: node[f.prop] ?? "",
            placeholder: "none",
            onchange: (e) => set(f.prop, e.target.value.trim()),
          })
        )
      );
    }
    return field(f.label, textInput(f.prop, f.placeholder ?? ""));
  };
  // A value a part follows, chosen from the house; its key in the scene is
  // there to be written by hand for whoever wants it.
  const valueRows = (f) => {
    const key = node[f.prop],
      from = doc.sources[key],
      eid = from?.ha ?? from?.history ?? null;
    return [
      field(
        f.label,
        el(
          "button",
          {
            type: "button",
            className: "ne-entity",
            onclick: async () => {
              const chosen = await pickEntity(null, f.label);
              if (!chosen) return;
              change(() => {
                const k = /^value_\d+$/.test(key ?? "") ? key : freshKey("value");
                doc.sources[k] = f.prop.startsWith("history")
                  ? { history: chosen.entity_id, hours: 24, points: 48 }
                  : { ha: chosen.entity_id };
                node[f.prop] = k;
                if (chosen.unit && !node.unit && fields.some((x) => x.prop === "unit"))
                  node.unit = chosen.unit;
              });
            },
          },
          phIcon("house-line"),
          el(
            "span",
            {},
            eid
              ? (ha.entities.find((e) => e.entity_id === eid)?.name ?? eid)
              : key || "Choose from Home Assistant",
            el("small", {
              textContent:
                eid ?? (key ? "a value of the scene" : "a sensor, a light, anything it has"),
            })
          ),
          phIcon("caret-right")
        )
      ),
      ex(field("Its value key", textInput(f.prop))),
    ];
  };

  // ---- what it shows -------------------------------------------------------
  const shows = [];
  if (tile && T.entity !== false && node.id) {
    shows.push(
      el(
        "button",
        {
          type: "button",
          className: "ne-entity",
          onclick: async () => {
            const chosen = await pickEntity(ACCEPTS[node.type], `${T.name}: shows`);
            if (chosen) bindEntity(node, chosen);
          },
        },
        phIcon("house-line"),
        el(
          "span",
          {},
          node.entity ? (entity?.name ?? node.entity) : "Choose from Home Assistant",
          entity
            ? el("small", { textContent: entityCaption(entity) })
            : el("small", {
                textContent: node.entity ? "Entity unavailable" : "Choose a device or sensor",
              })
        ),
        phIcon("caret-right")
      )
    );
    if (entity) shows[0].querySelector("small").dataset.entityState = entity.entity_id;
    if (node.entity && ha.configured && !ha.error && (!entity || entity.state === "unavailable")) {
      const suggestion = suggestReplacement(node);
      if (suggestion)
        shows.push(
          el(
            "button",
            {
              type: "button",
              className: "ne-entity",
              title: suggestion.entity_id,
              onclick: () => bindEntity(node, suggestion),
            },
            phIcon("arrows-left-right"),
            el(
              "span",
              {},
              "Use " + suggestion.name + "?",
              el("small", { textContent: "Suggested replacement · " + suggestion.entity_id })
            )
          )
        );
    }
    if (
      Array.isArray(node.related) &&
      doc.touches === "auto" &&
      (node.hold_auto || node.hold === undefined)
    ) {
      for (const link of node.related) {
        if (!link?.entity) continue;
        const reading = ha.entities.find((e) => e.entity_id === link.entity);
        shows.push(
          el(
            "div",
            { className: "ne-entity" },
            phIcon("info"),
            el(
              "span",
              {},
              reading?.name ?? link.entity,
              el("small", {
                textContent: "On hold · " + (reading ? entityCaption(reading) : "Unavailable"),
              })
            )
          )
        );
      }
    }
    if (["value", "gauge", "state", "list", "chart"].includes(node.type)) {
      const from = doc.sources[node.bind ?? node.history] ?? doc.sources[node.history];
      shows.push(
        el(
          "button",
          {
            type: "button",
            className: "ne-entity",
            onclick: async () => {
              const chosen = await pickWidgetField();
              if (!chosen) return;
              if (
                typeForField(chosen) !== node.type &&
                !(node.type === "gauge" && typeForField(chosen) === "value")
              )
                status(
                  `That value suits a ${TYPES[typeForField(chosen)].name.toLowerCase()} better; it is shown here as it can be.`
                );
              change(() => showWidget(node, chosen));
            },
          },
          phIcon("plugs-connected"),
          el(
            "span",
            {},
            from?.widget ? `${from.widget} · ${from.field ?? ""}` : "A widget's data",
            el("small", {
              textContent: from?.widget
                ? "read from the widget every few minutes"
                : "any Tesserae widget's own values",
            })
          ),
          phIcon("caret-right")
        )
      );
    }
    if (node.type === "image") {
      const of = node.entity ? null : picture;
      shows.push(...uploadParts(node, of));
      if (!of?.file)
        shows.push(
          el(
            "button",
            {
              type: "button",
              className: "ne-entity",
              onclick: async () => {
                const chosen = await pickTesserae();
                if (chosen) change(() => showTesserae(node, chosen));
              },
            },
            phIcon("squares-four"),
            el(
              "span",
              {},
              of ? pictureName(of) : "A dashboard or widget",
              el("small", {
                textContent: of ? "drawn by Tesserae" : "drawn by Tesserae, shown as a picture",
              })
            ),
            phIcon("caret-right")
          )
        );
    }
    if (node.entity)
      shows.push(
        el("button", {
          type: "button",
          className: "ne-link",
          textContent: "Stop using Home Assistant",
          onclick: () => change(() => wire(node, null)),
        })
      );
  }
  if (!tile && node.type === "image")
    // A picture written by hand keeps the key it is bound to: only what the
    // key stands for changes.
    shows.push(
      el(
        "button",
        {
          type: "button",
          className: "ne-entity",
          onclick: async () => {
            const chosen = await pickEntity(ACCEPTS.image, "Picture: shows", {
              accept: (e) => accepts("image", e),
            });
            if (!chosen) return;
            change(() => {
              const key =
                node.bind && doc.sources[node.bind]?.picture ? node.bind : freshKey("picture");
              doc.sources[key] = { picture: { ha: chosen.entity_id } };
              node.bind = key;
              if (chosen.domain === "camera" && node.live == null && !node.every) node.live = true;
            });
          },
        },
        phIcon("image"),
        el(
          "span",
          {},
          picture ? pictureWord(node) : "Choose from Home Assistant",
          el("small", { textContent: picture?.ha ?? "a camera, a player's cover, a person" })
        ),
        phIcon("caret-right")
      )
    );
  const camera =
    Boolean(node.live) || String(picture?.ha ?? node.entity ?? "").startsWith("camera.");
  if (node.type === "graph") shows.push(...graphRows(node));
  for (const f of fields) {
    if (secOf(f) !== "shows" || (tile && node.type !== "image")) continue;
    if (tile && !PART_FIELDS.image.includes(f)) continue;
    // A video's quality is nothing to a picture that does not play, and a
    // still's pace is nothing to one that does.
    if (node.type === "image" && f.prop === "quality" && !camera) continue;
    if (node.type === "image" && f.prop === "live" && !camera) continue;
    if (node.type === "image" && f.prop === "every" && node.live) continue;
    if (!tile && VALUE_PROPS.has(f.prop)) shows.push(...valueRows(f));
    else shows.push(control(f));
  }
  if (tile && !node.entity) {
    const names = {
      bind: "Value",
      level: "Level",
      target: "Set to",
      title: "Title",
      artist: "Artist",
      condition: "Condition",
    };
    shows.push(
      ...Object.keys(T.keys ?? {})
        .map((prop) => [prop, node[prop]])
        .filter(([, key]) => key && key in doc.data && !doc.sources[key])
        .map(([prop, key]) => [prop, heldInput(key)])
        .filter(([, input]) => input)
        .map(([prop, input]) => field(names[prop] ?? prop, input))
    );
  }
  if (inStack && node.entity) shows.push(showWhenField(node, entity));
  if (shows.length) sections.push(plain(sec("shows", "Shows", shows)));

  // ---- which kind of tile ----------------------------------------------------
  // The same thing can be shown several ways: a lamp as a light, a switch or a
  // slider; a sensor as a number, a dial or a chart.
  const kinds = !tile
    ? []
    : node.entity && !entity
      ? [node.type]
      : entity
        ? Object.keys(TYPES).filter((t) => t === node.type || accepts(t, entity))
        : Object.keys(TYPES).filter(
            (t) =>
              t === node.type ||
              (TYPES[t].group === T.group && !TYPES[t].plain === !T.plain && !TYPES[t].alone)
          );
  if (node.id && kinds.length > 1)
    sections.push(
      sec("kind", "Show it as", [
        el(
          "div",
          { className: "ne-kinds" },
          ...kinds.map((t) => {
            const b = el(
              "button",
              {
                type: "button",
                title: TYPES[t].name,
                onclick: () => t !== node.type && change(() => become(node, t, entity)),
              },
              phIcon(TYPES[t].ui),
              TYPES[t].name
            );
            b.setAttribute("aria-pressed", String(t === node.type));
            return b;
          })
        ),
      ])
    );

  // ---- how it looks ------------------------------------------------------------
  const look = [];
  if (tile && !T.plain) look.push(field("Name", textInput("label")), field("Icon", iconButton()));
  for (const f of fields) {
    if (tile ? PART_FIELDS.image.includes(f) : secOf(f) !== "look") continue;
    // Bars stand one on another only where there are two lots of bars.
    if (f.prop === "stacked" && seriesOf(node).filter((s) => s.kind === "bars").length < 2)
      continue;
    look.push(control(f));
  }
  if (tile && (kind === 0 || kind === 3 || kind === 4) && node.type !== "image")
    look.push(accentField(node));
  if (look.length) sections.push(plain(sec("look", "Looks", look)));
  sections.push(whenSection(node));

  // ---- what a finger does ---------------------------------------------------------
  const touch = [];
  const pageChoice = (prop, none) => {
    const select = el(
      "select",
      { onchange: (e) => set(prop, e.target.value) },
      ...(none ? [el("option", { value: "", textContent: none })] : []),
      ...others.map((p) => el("option", { value: p.id, textContent: pageName(p) }))
    );
    const now = typeof node[prop] === "string" ? node[prop] : "";
    if (now && !others.some((p) => p.id === now)) select.add(new Option(now, now));
    select.value = now;
    return select;
  };
  if (tile) {
    const row = touches.find((t) => t.id && t.id === node.id);
    if (row?.tap)
      touch.push(
        el(
          "p",
          { className: "ne-says" },
          el("b", { textContent: "A tap" }),
          ` ${row.tap.toLowerCase()}.`
        )
      );
    if (others.length) touch.push(field("A tap also opens", pageChoice("opens", "Nothing more")));
    if (!isSheet(doc.pages[page])) touch.push(...holdField(node));
  } else {
    // A key or a box is pressed; a bar, a stepper or a strip sends what it was set to.
    const acts = fields.some((f) => f.prop === "action"),
      pressed = acts && ["box", "key"].includes(node.type);
    const mine = /^tap_\d+$/.test(node.action ?? "");
    const choose = async (title, alone) => {
      const chosen = await pickEntity(null, title, {
        accept: (e) => {
          if (node.type === "hue") return e.domain === "light";
          if (node.type === "segments")
            return ["select", "input_select", "climate"].includes(e.domain);
          if (node.type === "bar" || node.type === "stepper")
            return accepts("slider", e) || accepts("climate", e);
          return (
            accepts("toggle", e) ||
            accepts("button", e) ||
            ["cover", "media_player"].includes(e.domain)
          );
        },
      });
      if (!chosen) return false;
      change(() => {
        const key = mine ? node.action : freshKey("tap");
        doc.actions[key] = actionFor(node.type, chosen);
        node.action = key;
        if (alone) delete node.opens;
      });
      return true;
    };
    const actionRows = (title, alone) => {
      const spec = doc.actions[node.action];
      return [
        el(
          "button",
          { type: "button", className: "ne-entity", onclick: () => choose(title, alone) },
          phIcon("lightning"),
          el(
            "span",
            {},
            spec ? actionWords(spec) : node.action || "Choose from Home Assistant",
            el("small", {
              textContent:
                spec?.entity_id ??
                (node.action
                  ? "an action of the scene"
                  : "a light, a scene, a script, anything it has"),
            })
          ),
          phIcon("caret-right")
        ),
        ex(field("Its action id", textInput("action"))),
      ];
    };
    const how = node.action && pressed ? "action" : node.opens ? "opens" : "";
    if (pressed || others.length || how) {
      const tap = el(
        "select",
        {
          onchange: async (e) => {
            const v = e.target.value;
            if (v === "action") {
              if (!(await choose("A tap: what it does", true))) e.target.value = how;
              return;
            }
            change(() => {
              if (mine) delete doc.actions[node.action];
              delete node.action;
              if (v === "opens") node.opens ||= others[0].id;
              else delete node.opens;
            });
          },
        },
        el("option", { value: "", textContent: "Does nothing" }),
        ...(others.length || how === "opens"
          ? [el("option", { value: "opens", textContent: "Opens a page" })]
          : []),
        ...(pressed
          ? [el("option", { value: "action", textContent: "Does something in the house" })]
          : [])
      );
      tap.value = how;
      touch.push(field("A tap", tap));
      if (how === "opens") touch.push(field("Which page", pageChoice("opens", "")));
      if (how === "action") {
        touch.push(...actionRows("A tap: what it does", false));
        if (node.opens) touch.push(field("And then opens", pageChoice("opens", "Nothing more")));
      }
    }
    if (acts && !pressed)
      touch.push(
        el("div", { className: "ne-field" }, "When it is set, it sets"),
        ...actionRows("What it sets", false)
      );
    for (const f of fields)
      if (secOf(f) === "touch" && f.prop !== "action") touch.push(plain(control(f)));
  }
  if (touch.length) sections.push(sec("touch", "Touch", touch));

  // ---- where it sits -----------------------------------------------------------
  const where = [];
  if (onGrid && grid() && sel >= 0) {
    const g = grid(),
      [cs, rs] = spanOf(host);
    const sizes = [
      [1, 1],
      [2, 1],
      [1, 2],
      [2, 2],
      [g.cols, 1],
      [g.cols, g.rows],
    ].filter(
      ([c, r], i, all) =>
        c <= g.cols &&
        r <= g.rows &&
        c >= leastOf(node.type, g)[0] &&
        r >= leastOf(node.type, g)[1] &&
        all.findIndex(([x, y]) => x === c && y === r) === i
    );
    const sizeTo = (c, r) =>
      change(() => {
        // Where it stands if it fits there, else the first place it does.
        const at = fits(host.at[0], host.at[1], c, r, sel) ? host.at : firstFree(c, r, sel);
        if (!at) return status("No room for that size on this page.");
        host.at = at;
        host.span = [c, r];
      });
    where.push(
      el(
        "div",
        { className: "ne-sizes" },
        ...sizes.map(([c, r]) => {
          const cell = el("i", {});
          cell.style.width = 8 * c + 2 * (c - 1) + "px";
          cell.style.height = 8 * r + 2 * (r - 1) + "px";
          const b = el(
            "button",
            {
              type: "button",
              title:
                c === g.cols && r === g.rows
                  ? "The whole page"
                  : c === g.cols && c > 2
                    ? "The full width"
                    : `${c} wide, ${r} high`,
              onclick: () => sizeTo(c, r),
            },
            el("span", { className: "ne-size-box" }, cell),
            `${c}×${r}`
          );
          b.setAttribute("aria-pressed", String(c === cs && r === rs));
          return b;
        })
      )
    );
    const grids = doc.pages
      .map((p, i) => [p, i])
      .filter(([p, i]) => i !== page && p.root?.type === "grid" && !isSheet(p));
    if (grids.length) {
      const to = el(
        "select",
        {
          onchange: (e) => e.target.value !== "" && moveToPage(sel, Number(e.target.value)),
        },
        el("option", { value: "", textContent: pageName(doc.pages[page], page) }),
        ...grids.map(([p, i]) =>
          el("option", { value: String(i), textContent: `Move to ${pageName(p, i)}` })
        )
      );
      where.push(field("On page", to));
    }
    if (!inStack)
      where.push(
        el(
          "button",
          {
            type: "button",
            className: "pbtn",
            title:
              "Put more tiles in this place, and show whichever matters now: a player while music plays, a clock the rest of the time.",
            onclick: () => makeStack(sel),
          },
          phIcon("stack"),
          " Make it a live stack"
        )
      );
  } else if (deep) {
    const siblings = parent?.children ?? [],
      index = path[path.length - 1],
      free = isFree(parent);
    if (free) {
      const at = placeOf(path) ?? {};
      const pair = (a, b) =>
        ex(
          el(
            "div",
            { className: "ne-field-row" },
            field(a.toUpperCase(), numberInput(a, at[a])),
            field(b.toUpperCase(), numberInput(b, at[b]))
          )
        );
      where.push(
        pair("x", "y"),
        pair("w", "h"),
        el(
          "button",
          {
            type: "button",
            className: "btn",
            title: "As wide and as high as the box it is in, from its top left corner",
            onclick: () =>
              change(() => {
                delete node.anchor;
                Object.assign(node, { x: 0, y: 0, w: "100%", h: "100%" });
              }),
          },
          phIcon("arrows-out"),
          path.length === 1 ? " Fill the page" : " Fill its box"
        )
      );
    }
    if (siblings.length > 1) {
      const shift = (by) => () =>
        change(() => {
          const to = index + by;
          if (to < 0 || to >= siblings.length) return;
          siblings.splice(to, 0, siblings.splice(index, 1)[0]);
          unhide();
          deep = [...path.slice(0, -1), to];
        });
      where.push(
        el(
          "div",
          { className: "ne-field-row" },
          el(
            "button",
            {
              type: "button",
              className: "btn",
              disabled: index >= siblings.length - 1,
              onclick: shift(1),
            },
            free ? "Forward" : "Later"
          ),
          el(
            "button",
            { type: "button", className: "btn", disabled: index <= 0, onclick: shift(-1) },
            free ? "Back" : "Earlier"
          )
        )
      );
    }
    for (const f of fields) if (!tile && secOf(f) === "place") where.push(plain(control(f)));
  }
  if (where.length) sections.push(sec(onGrid ? "size" : "place", "Place", where));

  // ---- for whoever wants the workings -------------------------------------------
  if (deep && isFree(node))
    sections.push(ex(sec("inside", "Add inside it", freeAdders(path).slice(1))));
  {
    // Everything the part says, as it is written.
    const own = Object.fromEntries(Object.entries(node).filter(([k]) => k !== "children"));
    const raw = el("textarea", {
      className: "ne-raw",
      spellcheck: false,
      value: JSON.stringify(own, null, 1),
    });
    raw.setAttribute("aria-label", "This part as JSON");
    raw.onchange = () => {
      let parsed;
      try {
        parsed = JSON.parse(raw.value);
      } catch (err) {
        return status("Not JSON: " + err.message);
      }
      status("");
      change(() => {
        for (const k of Object.keys(node)) if (k !== "children") delete node[k];
        Object.assign(node, parsed);
      });
    };
    sections.push(
      ex(
        sec("advanced", "Advanced", [
          el("p", {
            className: "ne-says",
            textContent: "This part as it is written in the scene.",
          }),
          raw,
        ])
      )
    );
  }

  const foot = [];
  if (deep && !node.id)
    foot.push(
      el(
        "button",
        {
          type: "button",
          className: "pbtn",
          onclick: () =>
            change(() => {
              const copy = structuredClone(node),
                index = path[path.length - 1];
              if (typeof copy.x === "number") copy.x += 16;
              if (typeof copy.y === "number") copy.y += 16;
              parent.children.splice(index + 1, 0, copy);
              unhide();
              deep = [...path.slice(0, -1), index + 1];
            }),
        },
        phIcon("copy"),
        " Duplicate"
      )
    );
  foot.push(
    el(
      "button",
      { type: "button", className: "pbtn ne-remove", onclick: removeSelected },
      phIcon("trash"),
      " Remove"
    )
  );
  box.replaceChildren(...sections, el("div", { className: "ne-foot" }, ...foot));
}

// A flat run of fields, cut at its rules into the inspector's folding sections.
// A part that begins with a heading is named by it; the first is named here.
function grouped(parts, first) {
  const groups = [[]];
  for (const part of parts) {
    if (part?.tagName === "HR") groups.push([]);
    else groups[groups.length - 1].push(part);
  }
  return groups
    .filter((g) => g.length)
    .map((g, i) => {
      const named = g[0]?.tagName === "H2" ? g.shift().textContent : i === 0 ? first : null;
      return named
        ? sec("page-" + named.toLowerCase(), named, g)
        : el("div", { className: "ne-group" }, ...g);
    });
}

// A tile's own accent: the page's, one of a few that sit well together, or any.
const ACCENTS = [
  ["#F5A524", "Amber"],
  ["#F0553A", "Orange"],
  ["#E5484D", "Red"],
  ["#D6409F", "Pink"],
  ["#8E4EC6", "Violet"],
  ["#3E63DD", "Blue"],
  ["#0091FF", "Sky"],
  ["#12A594", "Teal"],
  ["#46A758", "Green"],
];
function accentField(node) {
  const give = (to) =>
    change(() => {
      delete doc.sources[node.id + "_color"];
      if (to) node.accent = to;
      else delete node.accent;
    });
  const now = (node.accent ?? "").toUpperCase();
  const own = el(
    "button",
    {
      type: "button",
      className: "ne-swatch ne-swatch-own",
      title: "The page's accent",
      onclick: () => give(""),
    },
    phIcon("prohibit")
  );
  own.setAttribute("aria-pressed", String(!node.accent));
  // A lamp's tile can take the colour the lamp itself is.
  const lampKey = node.id + "_color";
  const lamp =
    node.entity?.startsWith("light.") && ["light", "toggle", "slider"].includes(node.type)
      ? el(
          "button",
          {
            type: "button",
            className: "ne-swatch ne-swatch-lamp",
            title: "The colour the light is",
            onclick: () =>
              change(() => {
                node.accent = "@" + lampKey;
                doc.sources[lampKey] = { ha: node.entity, attribute: "rgb_color", as: "color" };
              }),
          },
          phIcon("lightbulb")
        )
      : null;
  lamp?.setAttribute("aria-pressed", String(node.accent === "@" + lampKey));
  const any = el("input", {
    type: "color",
    className: "ne-swatch",
    title: "Any colour",
    value: /^#[0-9a-f]{6}$/i.test(node.accent ?? "") ? node.accent : "#888888",
    onchange: (e) => give(e.target.value),
  });
  return field(
    "Accent",
    el(
      "span",
      { className: "ne-swatches" },
      own,
      ...(lamp ? [lamp] : []),
      ...ACCENTS.map(([hex, name]) => {
        const b = el("button", {
          type: "button",
          className: "ne-swatch",
          title: name,
          onclick: () => give(hex),
        });
        b.style.background = hex;
        b.setAttribute("aria-pressed", String(now === hex));
        return b;
      }),
      any
    )
  );
}

// ---- a graph's series ---------------------------------------------------------------
//
// A graph draws one or more series, each the history of an entity. Each series
// reads a source of its own ({"history": entity, "hours", "points", "detail":
// true}) under a key made for it; the time range is the sources' hours, the same
// for every series of the graph.

// The ranges offered, with how many points each is drawn from: about one every
// five minutes for a few hours, one every few hours for a month.
const GRAPH_RANGES = [
  [6, "6 h", 72],
  [24, "24 h", 96],
  [72, "3 days", 144],
  [168, "7 days", 168],
  [720, "30 days", 180],
];
const GRAPH_KINDS = [
  ["line", "Line", "chart-line"],
  ["area", "Area", "mountains"],
  ["step", "Step", "wave-square"],
  ["bars", "Bars", "chart-bar"],
];
// Kinds of entity that are on or off: they are graphed as steps.
const STEPPED = new Set([
  "binary_sensor",
  "switch",
  "input_boolean",
  "light",
  "fan",
  "lock",
  "person",
  "device_tracker",
]);
const pointsFor = (hours) => GRAPH_RANGES.find(([h]) => h === hours)?.[2] ?? 96;
// The range chosen for a graph that has no series to hold it yet.
const graphWanted = new WeakMap();

// A graph's series as written, or as an older graph says them (history, history2).
function seriesOf(node) {
  if (Array.isArray(node.series)) return node.series;
  return [node.history, node.history2]
    .filter((k) => typeof k === "string" && k)
    .map((k) => ({ history: k, kind: node.kind === "bars" ? "bars" : "line" }));
}

// Inside a change: the graph's series, written as a list from now on.
function ensureSeries(node) {
  if (!Array.isArray(node.series)) {
    node.series = seriesOf(node);
    delete node.history;
    delete node.history2;
  }
  return node.series;
}

function graphHours(node) {
  for (const s of seriesOf(node)) {
    const hours = Number(doc.sources[s.history]?.hours);
    if (doc.sources[s.history]?.history && hours > 0) return hours;
  }
  return graphWanted.get(node) ?? 24;
}

// How many times a value key is named in the scene, outside the sources, the
// data and the actions: in a part's bind, a series, a colour ("@key").
function uses(key) {
  let count = 0;
  const walk = (v) => {
    if (typeof v === "string") {
      const bare = v.startsWith("@") ? v.slice(1) : v;
      if (bare === key || bare.startsWith(key + ".")) count++;
    } else if (Array.isArray(v)) v.forEach(walk);
    else if (v && typeof v === "object") Object.values(v).forEach(walk);
  };
  for (const [part, v] of Object.entries(doc))
    if (!["sources", "data", "actions"].includes(part)) walk(v);
  return count;
}

// Inside a change: the sources of these keys go when nothing names them any more.
function dropUnused(keys) {
  for (const key of keys)
    if (key && !uses(key)) {
      delete doc.sources[key];
      delete doc.data[key];
    }
}

// Inside a change: one series follows an entity, through a source of its own.
function followEntity(node, series, entity) {
  const old = series.history;
  const before = ha.entities.find((e) => e.entity_id === doc.sources[old]?.history);
  const key = old && doc.sources[old]?.history && uses(old) <= 1 ? old : freshKey("history");
  const hours = graphHours(node);
  doc.sources[key] = {
    history: entity.entity_id,
    hours,
    points: pointsFor(hours),
    detail: true,
  };
  series.history = key;
  if (!series.label || series.label === before?.name) series.label = entity.name;
  if (entity.unit && (!series.unit || series.unit === before?.unit)) series.unit = entity.unit;
  if (STEPPED.has(entity.domain) && series.kind !== "bars") series.kind = "step";
  if (old && old !== key) dropUnused([old]);
}

// A row of buttons of which one is in force.
function segmented(options, now, pick, label) {
  const row = el("div", { className: "ne-seg", role: "group", ariaLabel: label });
  for (const [value, word, icon] of options) {
    const b = el(
      "button",
      { type: "button", title: word, onclick: () => value !== now && pick(value) },
      ...(icon ? [phIcon(icon)] : []),
      el("span", { textContent: word })
    );
    b.dataset.value = String(value);
    b.setAttribute("aria-pressed", String(value === now));
    row.append(b);
  }
  return row;
}

const HISTORY_KINDS = [
  "sensor",
  "binary_sensor",
  "number",
  "input_number",
  "counter",
  "switch",
  "input_boolean",
];

// What the inspector shows of a graph: its series, a list to add to, order and
// take from, and the time range they cover.
function graphRows(node) {
  const list = seriesOf(node);
  const edit = (fn) =>
    change(() => {
      fn(ensureSeries(node));
    });
  const choose = async (i, title) => {
    const chosen = await pickEntity(HISTORY_KINDS, title);
    if (!chosen) return;
    edit((all) => {
      if (!all[i]) all[i] = { kind: all.some((s) => s.kind === "bars") ? "bars" : "line" };
      followEntity(node, all[i], chosen);
    });
  };
  const row = (s, i) => {
    const eid = doc.sources[s.history]?.history ?? null;
    const entity = ha.entities.find((e) => e.entity_id === eid);
    const dot = el("span", { className: "ne-series-dot" });
    // "color" is the scene's spelling; the renderer reads "colour" too.
    const hue = s.color ?? s.colour;
    if (hue) dot.style.background = hue;
    else dot.dataset.auto = "1";
    const setProp = (prop, value) =>
      edit((all) => {
        if (prop === "color") delete all[i].colour;
        if (value === "" || value === false || value === undefined) delete all[i][prop];
        else all[i][prop] = value;
      });
    const tool = (icon, title, onclick, disabled = false) =>
      el(
        "button",
        { type: "button", className: "ne-series-tool", title, disabled, onclick },
        phIcon(icon)
      );
    const colours = el(
      "span",
      { className: "ne-swatches" },
      (() => {
        const b = el(
          "button",
          {
            type: "button",
            className: "ne-swatch ne-swatch-own",
            title: "Its own, picked for it",
            onclick: () => setProp("color", ""),
          },
          phIcon("circle-dashed")
        );
        b.setAttribute("aria-pressed", String(!hue));
        return b;
      })(),
      ...ACCENTS.map(([hex, name]) => {
        const b = el("button", {
          type: "button",
          className: "ne-swatch",
          title: name,
          onclick: () => setProp("color", hex),
        });
        b.style.background = hex;
        b.setAttribute("aria-pressed", String((hue ?? "").toUpperCase() === hex));
        return b;
      })
    );
    const check = (prop, words) =>
      el(
        "label",
        { className: "ne-check" },
        el("input", {
          type: "checkbox",
          checked: Boolean(s[prop]),
          onchange: (e) => setProp(prop, e.target.checked),
        }),
        " " + words
      );
    const card = el(
      "div",
      { className: "ne-series" },
      el(
        "div",
        { className: "ne-series-head" },
        el(
          "button",
          {
            type: "button",
            className: "ne-entity",
            onclick: () => choose(i, "Graph: what this series shows"),
          },
          dot,
          el(
            "span",
            {},
            entity?.name ?? eid ?? "Choose from Home Assistant",
            el("small", { textContent: eid ?? "a sensor, a switch, anything with a history" })
          )
        ),
        tool(
          "arrow-up",
          "Move up",
          () => edit((all) => all.splice(i - 1, 0, ...all.splice(i, 1))),
          i === 0
        ),
        tool(
          "arrow-down",
          "Move down",
          () => edit((all) => all.splice(i + 1, 0, ...all.splice(i, 1))),
          i === list.length - 1
        ),
        tool("trash", "Remove this series", () =>
          edit((all) => {
            const [gone] = all.splice(i, 1);
            dropUnused([gone?.history]);
          })
        )
      ),
      field(
        "Name",
        el("input", {
          type: "text",
          value: s.label ?? "",
          placeholder: entity?.name ?? "",
          onchange: (e) => setProp("label", e.target.value.trim()),
        })
      ),
      field(
        "Drawn as",
        segmented(GRAPH_KINDS, s.kind ?? "line", (v) => setProp("kind", v), "Drawn as")
      ),
      field("Colour", colours),
      field(
        "Scale",
        segmented(
          [
            ["left", "Left"],
            ["right", "Right"],
          ],
          s.axis ?? "left",
          (v) => setProp("axis", v === "left" ? "" : v),
          "Scale"
        )
      ),
      el(
        "div",
        { className: "ne-series-checks" },
        check("band", "Lowest to highest"),
        check("average", "Average line")
      )
    );
    card.dataset.neSeries = String(i);
    return card;
  };
  const add = el(
    "button",
    {
      type: "button",
      className: "pbtn ne-series-add",
      onclick: () => choose(list.length, "Graph: add a series"),
    },
    phIcon("plus"),
    " Add a series"
  );
  add.dataset.neSeriesAdd = "";
  const hours = graphHours(node);
  const range = segmented(
    GRAPH_RANGES.map(([h, word]) => [h, word]),
    hours,
    (h) =>
      change(() => {
        graphWanted.set(node, h);
        for (const s of ensureSeries(node)) {
          const src = doc.sources[s.history];
          if (!src?.history) continue;
          src.hours = h;
          src.points = pointsFor(h);
          src.detail = true;
        }
      }),
    "Time range"
  );
  range.classList.add("ne-seg-range");
  return [
    field("Time range", range),
    el("div", { className: "ne-series-list" }, ...list.map(row), add),
  ];
}

// ---- pictures and logos from this computer -----------------------------------------
//
// A glass has no see-through, so an uploaded picture is painted on the colour it
// stands on: the page's, or a card's when it is in one. That colour is worked
// out again whenever the page changes, so a logo follows a change of theme.
function themeColour(name) {
  const accent = name === "accent" ? doc.accent : undefined;
  const palette = doc.palette?.[name];
  if (kind === 4) {
    const paper = name === "page" || name === "card";
    return accent ?? palette ?? (paper ? "#FFFFFF" : "#000000");
  }
  return (
    palette ??
    accent ??
    {
      page: ["#0C0D0F", "#EFEFE7"],
      card: ["#191B1F", "#FFFFFF"],
      text: ["#F4F5F6", "#17181A"],
      accent: ["#FFB24A", "#E4572E"],
    }[name][doc.theme === "light" ? 1 : 0]
  );
}
function fixGrounds() {
  const walk = (n) => {
    const of = doc.sources[n?.bind]?.picture;
    if (n?.type === "image" && of?.file) {
      of.over = themeColour(n.frame === false ? "page" : "card");
      if (of.tint_as) of.tint = themeColour(of.tint_as);
    }
    for (const c of n?.children ?? []) walk(c);
  };
  for (const p of doc.pages) walk(p.root);
}
function uploadParts(node, of) {
  const input = el("input", { type: "file", accept: "image/*", hidden: true });
  input.addEventListener("change", async () => {
    const file = input.files?.[0];
    if (!file) return;
    const body = new FormData();
    body.append("file", file);
    status("Uploading…");
    const resp = await fetch(urls.upload, { method: "POST", credentials: "same-origin", body });
    const got = await resp.json().catch(() => ({}));
    if (!resp.ok || !got.file) return status(got.error ?? "That could not be uploaded.");
    status("");
    change(() => {
      wire(node, null);
      doc.sources[node.bind] = { picture: { file: got.file } };
      node.frame = false; // a logo brings no card of its own
      if (node.label === TYPES.image.node.label) node.label = file.name.replace(/\.[^.]+$/, "");
    });
  });
  const parts = [
    input,
    el(
      "button",
      { type: "button", className: "ne-entity", onclick: () => input.click() },
      phIcon("upload-simple"),
      el(
        "span",
        {},
        of?.file ? "A picture from this computer" : "Upload a picture or logo",
        el("small", {
          textContent: of?.file ? "click to replace it" : "PNG, JPEG or WebP, up to 2 MB",
        })
      ),
      phIcon("caret-right")
    ),
  ];
  if (of?.file) {
    const tint = el(
      "select",
      {
        onchange: (e) =>
          change(() => {
            delete of.tint;
            delete of.tint_as;
            if (e.target.value) of.tint_as = e.target.value;
          }),
      },
      el("option", { value: "", textContent: "As it is" }),
      el("option", { value: "text", textContent: "In the page's text colour" }),
      el("option", { value: "accent", textContent: "In the accent colour" })
    );
    tint.value = of.tint_as ?? "";
    parts.push(field("Its colours", tint));
  }
  return parts;
}

// ---- live stacks ---------------------------------------------------------------
//
// A stack is several tiles in one place, of which the screen shows the one that
// matters now ("while" on a tile names the value that says so). The editor
// shows whichever tile of a stack is being worked on, by a "peek" it adds to
// what it hands the renderer and never to what it saves.
const peeks = new Map();
const peekOf = (stack) =>
  Math.min(peeks.get(stack.id) ?? 0, Math.max(0, (stack.children?.length ?? 1) - 1));
const shownValue = (key) => shown.get(key);
function rendered() {
  // Keep legacy switches editable. The renderer treats null as off, so
  // match the device's guarded status fallback for an indeterminate lock.
  const present = (key, node) => {
    if (
      node?.type !== "toggle" ||
      doc.sources[node.bind]?.on_state !== "locked" ||
      !doc.sources[node.bind]?.ha?.startsWith("lock.")
    )
      return node;
    if (typeof shownValue(node.bind) !== "boolean")
      return {
        ...node,
        type: "state",
        bind: "_missing_lock",
        label: node.label || "Lock",
        action: undefined,
      };
    return { ...node, guard: node.guard || { title: "Change " + (node.label || "lock") + "?" } };
  };
  const legacy = Object.values(doc.sources).some((s) => s?.on_state === "locked");
  if (tryIt && !legacy) return JSON.stringify(doc);
  // While arranging, the page is not dimmed for being left alone and nothing is
  // laid over it: resting and alerts are seen when the page is tried.
  let shown = { ...doc };
  if (legacy) shown.data = { ...doc.data, _missing_lock: "unavailable" };
  if (tryIt) return JSON.stringify(shown, present);
  delete shown.rest;
  delete shown.alerts;
  if (hiddenParts.size) {
    // What is out of sight while the page is worked on keeps its place in its
    // box, so every other part is still found where the document has it.
    shown = JSON.parse(JSON.stringify(shown));
    for (const key of hiddenParts) {
      const [id, at] = key.split(":");
      const steps = at.split("/").map(Number),
        last = steps.pop();
      const inside = steps.reduce(
        (n, i) => n?.children?.[i],
        shown.pages.find((p) => p.id === id)?.root
      );
      if (inside?.children?.[last]) inside.children[last] = { type: "box", x: 0, y: 0, w: 1, h: 1 };
    }
  }
  return JSON.stringify(shown, (key, value) =>
    value && value.type === "stack" && peeks.has(value.id)
      ? { ...value, peek: peekOf(value) }
      : stills(key, legacy ? present(key, value) : value)
  );
}

// When a tile for this entity is worth showing: the rules on offer, the likely one first.
const PRINT_IDLE = [
  "idle",
  "off",
  "offline",
  "standby",
  "ready",
  "finish",
  "finished",
  "failed",
  "unknown",
  "unavailable",
];
function liveRules(entity, node = null) {
  if (node?.type === "print")
    return [{ label: "While it is printing", spec: { off_states: PRINT_IDLE, linger: 120 } }];
  const d = entity?.domain,
    on = (label, states, linger) => ({
      label,
      spec: { on_states: states, ...(linger ? { linger } : {}) },
    });
  if (!entity) return [];
  if (d === "media_player")
    return [
      on("While it is playing or paused", ["playing", "paused", "buffering"], 60),
      on("Only while it is playing", ["playing", "buffering"], 20),
    ];
  if (d === "timer") return [on("While it is running", ["active", "paused"])];
  if (d === "cover" || d === "valve")
    return [on("While it is open", ["open", "opening", "closing"])];
  if (d === "lock") return [on("While it is unlocked", ["unlocked", "unlocking", "jammed"])];
  if (d === "vacuum" || d === "lawn_mower")
    return [on("While it is working", ["cleaning", "returning", "mowing"], 30)];
  if (d === "alarm_control_panel")
    return [on("While it is triggered or arming", ["triggered", "arming", "pending"])];
  if (d === "climate" || d === "water_heater")
    return [{ label: "While it is on", spec: { off_states: ["off"] } }];
  if (d === "person" || d === "device_tracker")
    return [on("While they are home", ["home"]), on("While they are away", ["not_home"])];
  // A plain reading is always worth showing; only a battery has a mark to fall under.
  if (d === "sensor" && !Number.isNaN(Number(entity.state)))
    return entity.device_class === "battery"
      ? [{ label: "While it is below 20%", spec: { below: 20 } }]
      : [];
  if (d === "sensor")
    return [
      {
        label: "While it is doing something",
        spec: {
          off_states: [
            "idle",
            "off",
            "standby",
            "ready",
            "finish",
            "finished",
            "offline",
            "unknown",
          ],
          linger: 60,
        },
      },
    ];
  return [on("While it is on", ["on"])];
}
const liveKey = (node) => node.id + "_live";
function setLive(node, spec) {
  const key = liveKey(node);
  // A printer is going or not by what its status says, not by how far it is.
  const about = node.type === "print" ? (doc.sources[node.state]?.ha ?? node.entity) : node.entity;
  if (!spec) {
    delete node.while;
    delete doc.sources[key];
    delete doc.data[key];
    return;
  }
  node.while = key;
  doc.sources[key] = { ha: about, ...spec };
  doc.data[key] = false;
}
// The same rule whatever order its keys come back in: the server sorts them.
const ruleText = (r) =>
  JSON.stringify(Object.entries(r ?? {}).sort(([a], [b]) => (a < b ? -1 : 1)));
const sameRule = (a, b) => ruleText(a) === ruleText(b);
// A stored rule without whose state it reads, to tell which of the offered ones it is.
const ruleOnly = (r) => Object.fromEntries(Object.entries(r ?? {}).filter(([k]) => k !== "ha"));

function makeStack(index) {
  change(() => {
    const node = kids()[index];
    const stack = { type: "stack", id: newId(), at: node.at, span: node.span, children: [node] };
    delete node.at;
    delete node.span;
    kids()[index] = stack;
    peeks.set(stack.id, 0);
    // A tile for something that comes and goes is at once shown only while it does.
    const entity = ha.entities.find((e) => e.entity_id === node.entity);
    if (
      node.type === "print" ||
      ["media_player", "timer", "vacuum", "lawn_mower"].includes(entity?.domain)
    )
      setLive(node, liveRules(entity, node)[0].spec);
  });
}

// A tile's name, for the stack's list.
const tileName = (n) => n.label || TYPES[n.type]?.name || n.type;

function stackSection(stack) {
  const at = peekOf(stack);
  const move = (i, by) =>
    change(() => {
      const [n] = stack.children.splice(i, 1);
      stack.children.splice(i + by, 0, n);
      peeks.set(stack.id, i + by);
    });
  const rows = stack.children.map((n, i) => {
    const entity = ha.entities.find((e) => e.entity_id === n.entity);
    const rule = doc.sources[n.while];
    const says = !n.while
      ? "Always"
      : (liveRules(entity, n).find((r) => sameRule(r.spec, ruleOnly(rule)))?.label ??
        "While its value is on");
    const row = el(
      "div",
      { className: "ne-stack-row" },
      el(
        "button",
        {
          type: "button",
          className: "ne-stack-pick",
          title: "Work on this tile",
          onclick: () => {
            peeks.set(stack.id, i);
            refresh();
          },
        },
        phIcon(TYPES[n.type]?.ui ?? "square"),
        el("span", {}, tileName(n), el("small", { textContent: says }))
      ),
      el(
        "button",
        { type: "button", title: "Earlier", disabled: i === 0, onclick: () => move(i, -1) },
        phIcon("arrow-up")
      ),
      el(
        "button",
        {
          type: "button",
          title: "Later",
          disabled: i === stack.children.length - 1,
          onclick: () => move(i, 1),
        },
        phIcon("arrow-down")
      ),
      el(
        "button",
        {
          type: "button",
          title: "Take out of the stack",
          onclick: () =>
            change(() => {
              const [gone] = stack.children.splice(i, 1);
              if (gone?.id) forget(gone.id);
              peeks.set(stack.id, Math.max(0, i - 1));
              // A stack of one is that tile again.
              if (stack.children.length === 1) {
                const last = stack.children[0];
                setLive(last, null);
                Object.assign(last, { at: stack.at, span: stack.span });
                kids()[kids().indexOf(stack)] = last;
                peeks.delete(stack.id);
              } else if (!stack.children.length) kids().splice(kids().indexOf(stack), 1);
            }),
        },
        phIcon("x")
      )
    );
    row.dataset.on = String(i === at);
    return row;
  });
  return sec("stack", "Live stack", [
    el("p", {
      className: "ne-says",
      textContent:
        "One place, several tiles: the screen shows the first one that has something going on.",
    }),
    el("div", { className: "ne-stack" }, ...rows),
    el(
      "button",
      {
        type: "button",
        className: "pbtn",
        onclick: async () => {
          const entity = await pickEntity(null, "Add to the stack");
          if (!entity) return;
          change(() => {
            const type = typeFor(entity);
            const node = { type, id: newId(), ...structuredClone(TYPES[type].node) };
            wire(node, entity);
            const rule = liveRules(entity, node)[0];
            if (rule) setLive(node, rule.spec);
            // Before the tiles that are always there, so it is seen when it matters.
            const first = stack.children.findIndex((n) => !n.while);
            const to = rule && first >= 0 ? first : stack.children.length;
            stack.children.splice(to, 0, node);
            peeks.set(stack.id, to);
          });
        },
      },
      phIcon("plus"),
      " Add a tile from Home Assistant"
    ),
  ]);
}

// Which rule shows a stack's tile: always, or one of those its entity suggests.
function showWhenField(node, entity) {
  const rules = liveRules(entity, node);
  const rule = doc.sources[node.while];
  const select = el(
    "select",
    {
      onchange: (e) =>
        change(() =>
          setLive(node, e.target.value === "" ? null : rules[Number(e.target.value)].spec)
        ),
    },
    el("option", { value: "", textContent: "Always" }),
    ...rules.map((r, i) => el("option", { value: String(i), textContent: r.label }))
  );
  const now = rules.findIndex((r) => sameRule(r.spec, ruleOnly(rule)));
  select.value = node.while && now >= 0 ? String(now) : "";
  return field("Show it", select);
}

// ---- show when -------------------------------------------------------------------
//
// Any part can be there only while a value is on ("when"), or only while it is
// not ("unless"). "is" names the one value that counts, compared exactly, type
// and case; with no "is", on is true, a number other than 0, "on", "true" or
// "playing" (tn_components.c, value_is). The value is a key of the scene: a
// thing of the house is given a source of its own, "when_1", as a value a part
// follows is given "value_1".

// The states a kind of thing in Home Assistant goes through, the likely one first.
const ON_OFF = new Set([
  "light",
  "switch",
  "fan",
  "input_boolean",
  "binary_sensor",
  "automation",
  "siren",
  "humidifier",
  "remote",
  "script",
  "schedule",
  "update",
]);
const STATES = {
  media_player: ["playing", "paused", "idle", "off", "standby", "buffering"],
  person: ["home", "not_home"],
  device_tracker: ["home", "not_home"],
  cover: ["open", "closed", "opening", "closing"],
  valve: ["open", "closed", "opening", "closing"],
  lock: ["unlocked", "locked", "jammed", "locking", "unlocking"],
  climate: ["heat", "cool", "heat_cool", "auto", "dry", "fan_only", "off"],
  water_heater: ["eco", "electric", "gas", "heat_pump", "performance", "off"],
  vacuum: ["cleaning", "docked", "returning", "idle", "paused", "error"],
  lawn_mower: ["mowing", "docked", "returning", "paused", "error"],
  alarm_control_panel: [
    "triggered",
    "armed_away",
    "armed_home",
    "armed_night",
    "arming",
    "pending",
    "disarmed",
  ],
  timer: ["active", "paused", "idle"],
  sun: ["above_horizon", "below_horizon"],
  weather: ["sunny", "clear-night", "partlycloudy", "cloudy", "rainy", "pouring", "snowy", "fog"],
};
const whenKey = (node) => node.when ?? node.unless ?? null;
// A node's "is" also says when a stack shows it ("while") and when a box is
// lit ("on"): there it is not this section's alone to change.
const sharedIs = (node) =>
  Boolean(node.while) || (node.type === "box" && typeof node.on === "string");
// The thing of the house a key reads as it is, or null: a key that reads an
// attribute, or works out on and off itself, has no states to offer.
function whenEntity(key) {
  const s = doc.sources?.[key];
  if (!s?.ha || Object.keys(s).some((k) => k !== "ha")) return null;
  return (
    ha.entities.find((e) => e.entity_id === s.ha) ?? {
      entity_id: s.ha,
      domain: String(s.ha).split(".")[0],
      name: s.ha,
    }
  );
}
function statesOf(entity) {
  if (!entity) return [];
  // "on" is "is on" itself, first in the list, so it is not offered twice.
  const known = ON_OFF.has(entity.domain) ? ["off"] : (STATES[entity.domain] ?? []);
  const now = entity.state;
  const more =
    typeof now === "string" &&
    now &&
    now !== "on" &&
    !known.includes(now) &&
    Number.isNaN(Number(now)) &&
    !["unknown", "unavailable"].includes(now);
  return more ? [...known, now] : known;
}
// The "is" a rule for a thing starts with: none where "on" already says it.
function firstIs(entity) {
  const d = entity?.domain;
  if (!d || ON_OFF.has(d)) return undefined;
  if (d === "media_player") return "playing";
  return STATES[d]?.[0];
}
const stateWords = (v) => String(v).replace(/_/g, " ");
const isWords = (v) =>
  v === undefined ? "is on" : "is " + (typeof v === "string" ? stateWords(v) : JSON.stringify(v));
// What a typed "is" stands for: a number, true or false, else the text itself.
const readIs = (t) => {
  const s = t.trim();
  if (/^-?\d+(\.\d+)?$/.test(s)) return Number(s);
  if (s === "true" || s === "false") return s === "true";
  return t;
};
// "when Living room speaker is playing", for the section's heading and the layers.
function whenSummary(node) {
  const key = whenKey(node);
  if (!key) return "";
  const entity = whenEntity(key);
  return `${node.when ? "when" : "hidden when"} ${entity?.name ?? key} ${isWords(node.is)}`;
}
// Inside a change: the rule as asked. "always" takes it away.
function writeWhen(node, mode, key, is) {
  const old = whenKey(node);
  delete node.when;
  delete node.unless;
  if (mode !== "always" && key) node[mode === "hide" ? "unless" : "when"] = key;
  if (!sharedIs(node)) {
    if (mode === "always" || is === undefined) delete node.is;
    else node.is = is;
  }
  if (old && old !== whenKey(node)) {
    told.delete(old);
    if (/^when_\d+$/.test(old)) dropUnused([old]);
  }
  // A rule changed is seen as the house has it again, not as it was asked to look.
  let dropped = false;
  for (const k of new Set([old, whenKey(node)]))
    if (k && asIf.delete(k)) {
      told.delete(k);
      dropped = true;
    }
  if (dropped) setTimeout(refreshValues);
}
// A thing of the house to show by: a source of its own, or one already made
// that reads the same thing as it is.
async function whenFromHouse(node, mode) {
  const chosen = await pickEntity(null, mode === "hide" ? "Hide when" : "Show when");
  if (!chosen) return drawInspector();
  change(() => {
    const now = whenKey(node);
    const same = (k) =>
      /^(when|value)_\d+$/.test(k) &&
      Object.keys(doc.sources[k]).length === 1 &&
      doc.sources[k].ha === chosen.entity_id;
    const key =
      Object.keys(doc.sources).find(same) ??
      (now && /^when_\d+$/.test(now) && uses(now) <= 1 ? now : freshKey("when"));
    doc.sources[key] = { ha: chosen.entity_id };
    writeWhen(node, mode, key, sharedIs(node) ? node.is : firstIs(chosen));
  });
  refreshValues(); // what the thing says now, not at the next round
}
// What the preview takes the value to be, for "Show as if".
const metValue = (node) => (node.is === undefined ? true : node.is);
const unmetValue = (node) => node.is === false;
function setAsIf(key, value) {
  if (value === undefined) {
    asIf.delete(key);
    told.delete(key);
    shown.delete(key);
    refresh(); // what the scene holds for it, then the house's own value
    refreshValues();
    return;
  }
  asIf.set(key, value);
  setPreview(key, value);
  drawInspector();
}
let whenTyped = null; // the node whose "is" is being typed rather than chosen
function whenSection(node) {
  const key = whenKey(node),
    mode = node.when ? "show" : node.unless ? "hide" : "always";
  const entity = key ? whenEntity(key) : null;
  const rows = [];
  const how = el(
    "select",
    {
      className: "ne-when-how",
      onchange: (e) => {
        const to = e.target.value;
        if (to === "always") return change(() => writeWhen(node, "always"));
        if (key) return change(() => writeWhen(node, to, key, node.is));
        whenFromHouse(node, to);
      },
    },
    el("option", { value: "always", textContent: "Always" }),
    el("option", { value: "show", textContent: "Show when" }),
    el("option", { value: "hide", textContent: "Hide when" })
  );
  how.value = mode;
  how.setAttribute("aria-label", "When it is there");
  const sentence = el("div", { className: "ne-when" }, how);
  if (key) {
    const what = el(
      "button",
      {
        type: "button",
        className: "ne-entity ne-when-what",
        title: entity ? entity.entity_id : "A value of the scene",
        onclick: () => whenFromHouse(node, mode),
      },
      phIcon(entity ? domainIcon(entity.domain) : "brackets-curly"),
      el("span", { textContent: entity?.name ?? key }),
      phIcon("caret-down")
    );
    const states = statesOf(entity);
    const typing = whenTyped === node || (node.is !== undefined && !states.includes(node.is));
    const is = el(
      "select",
      {
        className: "ne-when-is",
        disabled: sharedIs(node),
        title: sharedIs(node)
          ? node.while
            ? "In a live stack its value also says when the stack shows it, so it is set there."
            : "Its value also says when the box is lit, so it is set with that."
          : "",
        onchange: (e) => {
          const v = e.target.value;
          if (v === "other") {
            whenTyped = node;
            return drawInspector();
          }
          whenTyped = null;
          change(() => writeWhen(node, mode, key, v === "" ? undefined : v.slice(2)));
        },
      },
      el("option", { value: "", textContent: "is on" }),
      ...states.map((s) => el("option", { value: "s:" + s, textContent: "is " + stateWords(s) })),
      el("option", { value: "other", textContent: "is…" })
    );
    is.value = typing ? "other" : node.is === undefined ? "" : "s:" + node.is;
    is.setAttribute("aria-label", "Which value");
    sentence.append(what, is);
    rows.push(sentence);
    if (typing && !sharedIs(node)) {
      const typed = el("input", {
        type: "text",
        className: "ne-when-typed",
        value: node.is === undefined ? "" : String(node.is),
        placeholder: "a value, as the house says it",
        onchange: (e) => {
          whenTyped = null;
          change(() =>
            writeWhen(node, mode, key, e.target.value.trim() ? readIs(e.target.value) : undefined)
          );
        },
      });
      typed.setAttribute("aria-label", "The value it is");
      rows.push(typed);
    }
    rows.push(
      el("p", {
        className: "ne-says",
        textContent:
          node.is === undefined
            ? "On means on, playing, true or a number other than 0."
            : "Exactly this value, as the house says it.",
      })
    );
    // The preview's own: never sent to the house.
    const now = asIf.has(key) ? (asIf.get(key) === metValue(node) ? "met" : "unmet") : "";
    const asIfRow = segmented(
      [
        ["", "As it is"],
        ["met", "Met"],
        ["unmet", "Not met"],
      ],
      now,
      (v) =>
        setAsIf(key, v === "met" ? metValue(node) : v === "unmet" ? unmetValue(node) : undefined),
      "Preview as if"
    );
    asIfRow.classList.add("ne-when-asif");
    // Not a <label>: a label hands a click on any of its buttons to its first one.
    rows.push(el("div", { className: "ne-field" }, "In the preview, as if", asIfRow));
  } else rows.push(sentence);
  rows.push(
    ex(
      field(
        "Its value key",
        el("input", {
          type: "text",
          value: key ?? "",
          placeholder: "a key of the scene",
          onchange: (e) => {
            const typed = e.target.value.trim();
            change(() =>
              writeWhen(
                node,
                typed ? (mode === "always" ? "show" : mode) : "always",
                typed,
                node.is
              )
            );
          },
        })
      )
    )
  );
  return sec("when", "Show when", rows, key ? whenSummary(node) : "");
}

// ---- warnings --------------------------------------------------------------------
//
// What in the page will not draw or work as written: the server's own list
// (app/native_lint.py), asked for a moment after a change and only when the
// document is not the one last asked about. Each line names a page and a path
// of nodes; the editor reads that back to the part it names, to pick it and
// to mark it, and offers a fix where one is plain.
let warnings = [],
  lintTimer = 0,
  lintedText = null;
function lintSoon() {
  clearTimeout(lintTimer);
  lintTimer = setTimeout(lint, 700);
}
async function lint() {
  if (!urls.warnings || !doc) return;
  const text = JSON.stringify(doc);
  if (text === lintedText) return;
  lintedText = text;
  let got;
  try {
    const resp = await fetch(urls.warnings, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: text,
    });
    got = await resp.json();
  } catch {
    lintedText = null;
    return;
  }
  if (JSON.stringify(doc) !== text) return lintSoon(); // changed while it was asked
  const before = JSON.stringify(warnings.map((w) => w.line));
  warnings = (got.warnings ?? []).map(readWarning);
  drawWarnings();
  if (JSON.stringify(warnings.map((w) => w.line)) === before) return;
  drawTree();
  // Not under a hand that is typing in the inspector.
  if (
    !$("inspector").contains(document.activeElement) ||
    document.activeElement.tagName === "BUTTON"
  )
    drawInspector();
}
// `page[1] "Music" > card[0] > icon[2]#n1: unknown icon "speeker"` as
// { page: 1, path: [0, 2], problem }. A line about the document has no page;
// one about what a list draws for each item names its list.
function readWarning(line) {
  const w = { line, page: -1, path: null, problem: line };
  const m = /^page\[(\d+)\] /.exec(line);
  if (!m) {
    const cut = line.indexOf(": ");
    if (cut > 0) w.problem = line.slice(cut + 2);
    return w;
  }
  w.page = Number(m[1]);
  const p = doc.pages[w.page];
  const head = `"${p ? String(p.title || p.id || "") : ""}"`;
  let rest = line.slice(m[0].length);
  if (!rest.startsWith(head)) {
    w.problem = rest.replace(/^"[^"]*": /, "");
    return w;
  }
  rest = rest.slice(head.length);
  const step = /^ > ([a-z_]+)(?:\[(\d+)\])?(?:#[^\s:>]+)?/;
  let root = true,
    inside = true;
  w.path = [];
  for (let s; (s = step.exec(rest)); rest = rest.slice(s[0].length)) {
    if (root) root = false;
    else if (inside && s[2] !== undefined) w.path.push(Number(s[2]));
    else inside = false; // inside a list's item: the list is the part
  }
  w.problem = rest.replace(/^: /, "");
  return w;
}
const nodeOn = (i, path) => path.reduce((n, j) => n?.children?.[j], doc.pages[i]?.root);
const warningsAt = (path) => warnings.filter((w) => w.page === page && samePath(w.path, path));
function whereWords(w) {
  if (w.page < 0) return "The screen";
  const p = doc.pages[w.page];
  const node = w.path ? nodeOn(w.page, w.path) : null;
  const name = p ? pageName(p, w.page) : `Page ${w.page + 1}`;
  return node && w.path.length ? `${name} › ${describe(node)}` : name;
}
function goToWarning(w) {
  if (w.page < 0 || !doc.pages[w.page]) return;
  if (w.page !== page) goToPage(w.page);
  pickDeep(w.path?.length ? w.path : null);
}
// The fix a warning plainly asks for, as [words, icon, do it], or none.
function fixesFor(w) {
  if (w.page < 0 || !w.path) return [];
  const node = nodeOn(w.page, w.path);
  if (!node) return [];
  const fixes = [];
  let m = /^unknown key "([^"]+)" on an? [a-z_]+: it is ignored \(did you mean "([^"]+)"\?\)$/.exec(
    w.problem
  );
  if (m && m[1] in node && !(m[2] in node)) {
    const [, from, to] = m;
    fixes.push([
      `Make it “${to}”`,
      "check",
      () =>
        change(() => {
          node[to] = node[from];
          delete node[from];
        }),
    ]);
  }
  m = /^(?:(icon_on): )?unknown icon "([^"]+)"(?: \(did you mean "([^"]+)"\?\))?/.exec(w.problem);
  if (m && node[m[1] ?? "icon"] === m[2]) {
    const prop = m[1] ?? "icon",
      near = m[3];
    if (near) fixes.push([`Use “${near}”`, near, () => change(() => (node[prop] = near))]);
    fixes.push([
      "Choose an icon",
      "smiley",
      async () => {
        const name = await pickIcon();
        if (name) change(() => (node[prop] = name));
      },
    ]);
  }
  m = /^(opens|hold\.opens) "([^"]+)" names no page/.exec(w.problem);
  const holder = m && (m[1] === "opens" ? node : node.hold);
  if (m && holder?.opens === m[2]) {
    const pages = doc.pages.filter((p, i) => i !== w.page && !isSheet(p) && p.id);
    if (pages.length)
      fixes.push([
        "Choose a page",
        "file",
        async () => {
          const to = await pick(
            "Which page it opens",
            pages.map((p) => ({
              value: p.id,
              label: pageName(p),
              sub: p.id,
              icon: "file",
              search: `${pageName(p)} ${p.id}`.toLowerCase(),
            }))
          );
          if (to) change(() => (holder.opens = to));
        },
      ]);
  }
  return fixes;
}
function warningRow(w, onPick) {
  const fixes = fixesFor(w).map(([words, icon, run]) =>
    el(
      "button",
      {
        type: "button",
        className: "ne-warn-fix",
        onclick: () => {
          $("warnings-dialog").close();
          run();
        },
      },
      phIcon(icon),
      " " + words
    )
  );
  const main = onPick
    ? el(
        "button",
        { type: "button", className: "ne-warn-main", disabled: w.page < 0, onclick: onPick },
        phIcon("warning"),
        el("span", {}, w.problem, el("small", { textContent: whereWords(w) }))
      )
    : el(
        "p",
        { className: "ne-warn-main" },
        phIcon("warning"),
        el("span", { textContent: w.problem })
      );
  return el(
    "div",
    { className: "ne-warn" },
    main,
    ...(fixes.length ? [el("div", { className: "ne-warn-fixes" }, ...fixes)] : [])
  );
}
function drawWarnings() {
  const b = $("warnings");
  b.hidden = !warnings.length;
  b.dataset.count = String(warnings.length);
  $("warnings-count").textContent = String(warnings.length);
  b.title = `${warnings.length} ${warnings.length === 1 ? "thing" : "things"} on this panel will not draw or work as written`;
  const dialog = $("warnings-dialog");
  if (!dialog.open) return;
  if (!warnings.length) return dialog.close();
  $("warnings-list").replaceChildren(
    ...warnings.map((w) =>
      warningRow(w, () => {
        dialog.close();
        goToWarning(w);
      })
    )
  );
}
$("warnings").addEventListener("click", () => {
  $("warnings-dialog").showModal();
  drawWarnings();
});
// The part's own warnings, at the top of the inspector.
function partWarnings(path) {
  const here = warningsAt(path);
  return here.length
    ? [el("div", { className: "ne-warns" }, ...here.map((w) => warningRow(w, null)))]
    : [];
}
// Small marks beside a part in the layers: a rule for when it is there, and a warning.
function partMarks(node, at) {
  const marks = [];
  if (whenKey(node)) {
    const m = el("span", { className: "ne-layer-mark", title: "Shown only " + whenSummary(node) });
    m.append(phIcon("funnel-simple"));
    m.dataset.mark = "when";
    marks.push(m);
  }
  const warned = warningsAt(at);
  if (warned.length) {
    const m = el("span", {
      className: "ne-layer-mark ne-layer-warn",
      title: warned.map((w) => w.problem).join("\n"),
    });
    m.append(phIcon("warning"));
    m.dataset.mark = "warning";
    marks.push(m);
  }
  return marks;
}

// The inspector's heading: what is picked, and what kind of thing it is.
function inspTitle(title, meta = "") {
  $("insp-title").textContent = title;
  $("insp-meta").textContent = meta;
}

// A section of the inspector, with a heading that folds it; which are open is
// remembered, as the canvas editor remembers its own.
const SEC_KEY = "tesserae.native.sections";
function sec(key, title, rows, note = "") {
  let open = {};
  try {
    open = JSON.parse(localStorage.getItem(SEC_KEY)) || {};
  } catch {
    /* private mode */
  }
  const isOpen = key in open ? open[key] : true;
  const body = el("div", { className: "isec-b", hidden: !isOpen }, ...rows);
  const head = el(
    "button",
    {
      type: "button",
      className: "isec-h",
      onclick: () => {
        body.hidden = !body.hidden;
        wrap.classList.toggle("is-open", !body.hidden);
        head.setAttribute("aria-expanded", String(!body.hidden));
        open[key] = !body.hidden;
        try {
          localStorage.setItem(SEC_KEY, JSON.stringify(open));
        } catch {
          /* private mode */
        }
      },
    },
    el("i", { className: "ph-bold ph-caret-right isec-car" }),
    el("span", { textContent: title }),
    // A word of what is set inside, seen with the section folded.
    ...(note ? [el("small", { className: "isec-note", textContent: note, title: note })] : [])
  );
  head.setAttribute("aria-expanded", String(isOpen));
  const wrap = el("div", { className: "isec" + (isOpen ? " is-open" : "") }, head, body);
  return wrap;
}

// A tile becomes another kind of tile for the same thing: it keeps its place,
// its name and what it shows, and is wired again as the new kind.
function become(node, type, entity) {
  const keep = { id: node.id, label: node.label };
  const related = node.entity === entity?.entity_id ? node.related : null;
  // Where it stands goes with it: its cells on a grid, its pixels on a page drawn freely.
  for (const key of [
    "at",
    "span",
    "while",
    "x",
    "y",
    "w",
    "h",
    "anchor",
    "guard",
    "when",
    "unless",
    "is",
    "opens",
    "accent",
    "do",
  ])
    if (node[key] !== undefined) keep[key] = node[key];
  if (!node.hold_auto && node.hold !== undefined) keep.hold = node.hold;
  const rule = doc.sources[node.while]; // a stack's "show when" outlives the change of kind
  forget(node.id);
  for (const key of Object.keys(node)) delete node[key];
  Object.assign(node, { type, ...keep, ...structuredClone(TYPES[type].node) });
  if (keep.label) node.label = keep.label;
  const least = leastOf(type, grid());
  if (grid() && node.at && (spanOf(node)[0] < least[0] || spanOf(node)[1] < least[1])) {
    const index = kids().indexOf(node);
    const span = [Math.max(spanOf(node)[0], least[0]), Math.max(spanOf(node)[1], least[1])];
    const at = fits(node.at[0], node.at[1], span[0], span[1], index)
      ? node.at
      : firstFree(span[0], span[1], index);
    if (at) {
      node.at = at;
      node.span = span;
    }
  }
  wire(node, entity ?? null);
  if (related) node.related = related;
  if (rule && node.while) {
    doc.sources[node.while] =
      entity && node.while === liveKey(node) ? { ...rule, ha: entity.entity_id } : rule;
    doc.data[node.while] = false;
  }
}

// A picture node shows something of Tesserae's.
function showTesserae(node, chosen) {
  wire(node, null);
  doc.sources[node.bind] = { picture: chosen.of, every: 300 };
  if (!node.label || node.label === TYPES.image.node.label) node.label = chosen.name;
  if (node.icon === TYPES.image.node.icon) node.icon = "gauge";
}

// ---- values, saving, the rest -------------------------------------------------------

// The page as it was last loaded or saved here, and the server's mark of the
// saved one. When the mark moves and nothing here is unsaved, somebody else
// saved the page (an agent, over MCP): the editor takes it, so the page is
// seen coming together. With unsaved changes it only says so.
let savedText = null,
  savedMark = null,
  saving = false,
  valueTimer = 0,
  previewSeq = 0,
  lastPreview = 0;
const dirty = () => savedText !== null && JSON.stringify(doc) !== savedText;
function updateDirty() {
  const changed = dirty();
  $("dirty").hidden = !changed;
  if (changed && $("status").textContent.startsWith("Saved")) status("");
}
window.addEventListener("beforeunload", (e) => {
  if (!dirty()) return;
  e.preventDefault();
  e.returnValue = true;
});

async function readScene() {
  const response = await fetch(urls.scene, { credentials: "same-origin" });
  if (!response.ok) throw new Error("Could not load this panel.");
  return { scene: await response.json(), mark: response.headers.get("ETag")?.replaceAll('"', "") };
}

async function followSaved(got) {
  if (
    typeof got.enabled === "boolean" &&
    document.activeElement !== $("enabled") &&
    !$("enabled").disabled
  )
    $("enabled").checked = got.enabled;
  if (!got.revision || got.revision === savedMark || saving) return false;
  if (dirty()) {
    status(
      "This panel changed elsewhere. Your edits are still here. Reload to see the saved version."
    );
    return false;
  }
  const base = savedMark;
  const latest = await readScene();
  if (dirty() || saving || savedMark !== base) return false;
  doc = latest.scene;
  savedMark = latest.mark;
  future.length = 0;
  normalise();
  savedText = JSON.stringify(doc);
  page = Math.min(page, doc.pages.length - 1);
  sel = -1;
  deep = null;
  history.length = 0;
  await reshape();
  status("Updated: the page was saved from somewhere else.");
  return true;
}

async function refreshValues() {
  const seq = ++previewSeq;
  const body = JSON.stringify({ sources: doc.sources ?? {} });
  try {
    // Asked with the document's own sources, so a component shows what it is
    // bound to before the page is saved.
    const got = await (
      await fetch(urls.preview, {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body,
      })
    ).json();
    if (seq < lastPreview || body !== JSON.stringify({ sources: doc.sources ?? {} })) return;
    // A newer request may still be in flight on a slow connection. Only a
    // newer response makes this one stale.
    lastPreview = seq;
    if (await followSaved(got)) return refreshValues();
    if (seq < lastPreview || body !== JSON.stringify({ sources: doc.sources ?? {} })) return;
    readings = got.readings ?? {};
    for (const line of $("inspector").querySelectorAll("[data-reading]"))
      facesUI.report(line, readings[line.dataset.reading]);
    const before = JSON.stringify([...shown]);
    let lockChanged = false;
    for (const [key, value] of Object.entries(got.values ?? {})) {
      if (doc.sources[key]?.on_state === "locked" && typeof shown.get(key) !== typeof value)
        lockChanged = true;
      setPreview(key, value);
    }
    if (lockChanged) refresh();
    if (JSON.stringify([...shown]) !== before) thumbsSoon();
    const device = $("device");
    device.dataset.on = got.connected ? "1" : "0";
    device.textContent = got.connected ? "● screen connected" : "○ screen not connected";
    device.title = device.textContent;
    for (const [key, value] of Object.entries(got.values ?? {})) {
      const source = doc.sources[key];
      if (!source?.ha || Object.keys(source).some((k) => k !== "ha" && k !== "lock_status"))
        continue;
      const entity = ha.entities.find((e) => e.entity_id === source.ha);
      if (!entity) continue;
      entity.state = value == null ? "unavailable" : String(value);
      const current = $("inspector").querySelector("[data-entity-state]");
      if (current?.dataset.entityState === entity.entity_id)
        current.textContent = entityCaption(entity);
      const row = $("catalog").querySelector(
        '[title="' + CSS.escape(entity.entity_id) + '"] small'
      );
      if (row) {
        row.textContent = tileCaption(entity);
        row.closest(".ne-catalog-row").dataset.state = entity.state;
      }
    }
    updateAvailability();
    // What the screen's firmware said of itself on its last check-in.
    const fw = got.firmware,
      notice = $("notice");
    const message = !fw
      ? ""
      : !fw.native
        ? "This screen's firmware cannot draw a native screen. It keeps showing dashboards until it has firmware with the native screen built in."
        : fw.store === false
          ? "This screen cannot keep its page: it got this firmware over the air, and the space for a page is only made when it is flashed over USB. It still works, but it asks the server for its page on every wake, which shows as two full refreshes, and it has nothing to show while the server is away. Flash it once over USB to fix that."
          : "";
    notice.hidden = !message;
    notice.textContent = message;
  } catch {
    if (seq === previewSeq && body === JSON.stringify({ sources: doc.sources ?? {} })) {
      for (const line of $("inspector").querySelectorAll("[data-reading]"))
        facesUI.report(line, { state: "error", reason: "Could not check for a reading." });
    }
  }
}

async function save() {
  if (saving || !doc) return false;
  const sent = JSON.stringify(doc);
  saving = $("save").disabled = true;
  status("Saving…");
  try {
    const resp = await fetch(urls.scene, {
      method: "PUT",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", "If-Match": '"' + savedMark + '"' },
      body: sent,
    });
    const got = await resp.json().catch(() => ({}));
    if (!resp.ok || !got.ok) {
      status(got.error ?? "Could not save. Your edits are still here.");
      return false;
    }
    savedText = sent;
    savedMark = got.revision;
    updateDirty();
    status(
      dirty()
        ? "You have newer changes to save."
        : !$("enabled").checked
          ? 'Saved. Tick "Use on this screen" to show it.'
          : got.connected
            ? "Saved. Screen connected."
            : "Saved. Waiting for the screen to connect."
    );
    refreshValues();
    return !dirty();
  } catch {
    status("Could not confirm the save. Check the connection and try again.");
    return false;
  } finally {
    saving = $("save").disabled = false;
  }
}

// The preview's clock. Playing (as it always has been), it runs in real time
// and whatever blinks, drifts, spins or rolls moves. Paused, it runs only a
// moment after something changes (the page built again, a value, a finger,
// a picture come), long enough for the page to settle, then holds still.
// Paper never moves whatever this says: the renderer has no motion on paper.
const PLAY_KEY = "tesserae.native.motion";
let playing = true;
try {
  playing = localStorage.getItem(PLAY_KEY) !== "paused";
} catch {
  /* private mode */
}
let wakeUntil = 0;
function wakePreview(ms = 1200) {
  wakeUntil = Math.max(wakeUntil, performance.now() + ms);
}
const paper = () => kind !== 0;
function drawPlay() {
  const b = $("play");
  const moving = playing && !paper();
  b.disabled = paper();
  b.setAttribute("aria-pressed", String(moving));
  b.title = paper()
    ? "Nothing moves on paper"
    : moving
      ? "Pause the preview's motion"
      : "Play the preview's motion: blink, drift, spin and roll as on the glass";
  b.setAttribute("aria-label", moving ? "Pause motion" : "Play motion");
  b.replaceChildren(phIcon(moving ? "pause" : "play"));
}
$("play").addEventListener("click", () => {
  playing = !playing;
  try {
    localStorage.setItem(PLAY_KEY, playing ? "playing" : "paused");
  } catch {
    /* private mode */
  }
  drawPlay();
});

let last = 0;
function frame(now) {
  // Paper keeps its clock running as before: nothing on it moves.
  const runs = playing || paper() || now < wakeUntil;
  if (runs && tn._tnw_step(Math.round(last ? Math.min(now - last, 250) : 16))) {
    const p = tn._tnw_pixels();
    image.data.set(tn.HEAPU8.subarray(p, p + image.data.length));
    ctx.putImageData(image, 0, 0);
  }
  if (tryIt) {
    const active = doc.pages[tn._tnw_page()];
    const title = active?.modal ? active.title : "";
    if (active?.modal) pressed.remove();
    if (canvas.dataset.details !== title) {
      canvas.dataset.details = title;
      canvas.setAttribute(
        "aria-label",
        title ? title + " controls. Escape to close." : "Try panel"
      );
    }
  }
  while (tn._tnw_take_action()) {
    /* a tap in the preview only shows; the screen's own taps act */
  }
  for (let asked; (asked = tn._tnw_take_image_request());) {
    const [key, w, h] = tn.UTF8ToString(asked).split("\n");
    loadPicture(tn, key, Number(w), Number(h));
  }
  last = now;
  requestAnimationFrame(frame);
}

function point(e, down) {
  if (!tryIt) return;
  wakePreview();
  const r = canvas.getBoundingClientRect();
  tn._tnw_pointer(
    Math.round(((e.clientX - r.left) * W) / r.width),
    Math.round(((e.clientY - r.top) * H) / r.height),
    down ? 1 : 0
  );
}
// A press on the preview while it is being tried, start to finish: where it
// went down, where it lifted and how long it took. Demo (below) sends it on
// to the real screen, or writes it into its script.
let press = null,
  onPress = null;
const glassPoint = (e) => {
  const r = canvas.getBoundingClientRect();
  const at = (v, of) => Math.max(0, Math.min(of - 1, Math.round(v)));
  return [at(((e.clientX - r.left) * W) / r.width, W), at(((e.clientY - r.top) * H) / r.height, H)];
};
// The overlay stays outside the native canvas so the saved layout and
// the renderer’s hit testing are unchanged.
const pressed = el("div", { className: "ne-pressed" });
function showPress([x, y]) {
  pressed.remove();
  const active = doc.pages[tn._tnw_page()];
  if (active?.modal || active?.root?.type !== "grid") return;
  const scale = canvas.clientWidth / W;
  for (let i = 0; i < (active.root.children?.length ?? 0); i++) {
    const r = rect(i);
    if (!r || x < r.x || x >= r.x + r.w || y < r.y || y >= r.y + r.h) continue;
    place(pressed, {
      left: r.x * scale,
      top: r.y * scale,
      width: r.w * scale,
      height: r.h * scale,
    });
    $("glassbox").append(pressed);
    return;
  }
}
canvas.addEventListener("contextmenu", (e) => {
  if (tryIt) e.preventDefault();
});
canvas.addEventListener("pointerdown", (e) => {
  canvas.setPointerCapture(e.pointerId);
  point(e, true);
  if (tryIt) {
    press = { at: performance.now(), from: glassPoint(e) };
    showPress(press.from);
  }
});
canvas.addEventListener("pointermove", (e) => {
  if (press && pressed.isConnected) {
    const [x, y] = glassPoint(e);
    if (Math.hypot(x - press.from[0], y - press.from[1]) > 10) pressed.remove();
  }
  if (e.buttons) point(e, true);
});
canvas.addEventListener("pointerup", (e) => {
  point(e, false);
  if (press && onPress) onPress(press.from, glassPoint(e), performance.now() - press.at, press.at);
  pressed.remove();
  press = null;
});
canvas.addEventListener("pointercancel", (e) => {
  point(e, false);
  pressed.remove();
  press = null;
});

$("try").addEventListener("change", (e) => {
  pressed.remove();
  tryIt = e.target.checked;
  canvas.tabIndex = tryIt ? 0 : -1;
  if (!tryIt) delete canvas.dataset.details;
  sel = -1;
  deep = null;
  refresh(); // resting and alerts are part of the page only while it is tried
  drawOverlay();
  drawInspector();
});
$("save").addEventListener("click", save);
// The panel's name, in the bar: typed over in place, kept when it is left.
{
  const title = $("title");
  let kept = title.textContent.trim();
  title.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      title.blur();
    } else if (e.key === "Escape") {
      title.textContent = kept;
      title.blur();
    }
  });
  title.addEventListener("blur", async () => {
    const name = title.textContent.replace(/\s+/g, " ").trim();
    if (!name || name === kept) {
      title.textContent = kept;
      return;
    }
    const resp = await fetch(root.dataset.renameUrl, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name }),
    });
    const got = resp.ok ? await resp.json() : null;
    if (got && got.ok) {
      kept = got.name;
      document.title = document.title.replace(/^.*? · /, kept + " · ");
      status("Renamed.");
    } else {
      status("Could not rename it.");
    }
    title.textContent = kept;
  });
}
// The screens this panel is on. It is kept with each of them, so ticking one
// puts a panel of the same scene there, and a save here reaches them all.
{
  const dialog = $("screens-dialog"),
    list = $("screens-list"),
    here = $("where").textContent.replace(/ and \d+ more$/, "");
  const send = async (url, body) => {
    const resp = await fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    return resp.ok ? resp.json() : null;
  };
  const draw = (screens) => {
    const more = screens.filter((s) => s.on && !s.here).length;
    $("where").textContent = here + (more ? ` and ${more} more` : "");
    list.replaceChildren(
      ...screens.map((s) => {
        const tick = el("input", { type: "checkbox", checked: s.on, disabled: s.here });
        tick.addEventListener("change", async () => {
          if (tick.checked && (dirty() || savedMark === "0")) {
            tick.checked = false;
            dialog.close();
            status("Save your panel before adding another screen.");
            return;
          }
          tick.disabled = true;
          const got = await send(root.dataset.screensUrl, { screen: s.id, on: tick.checked });
          if (got?.ok) {
            draw(got.screens);
            status(tick.checked ? `On ${s.name} too.` : `Taken off ${s.name}.`);
          } else {
            status("Could not change that screen.");
            load();
          }
        });
        const row = el(
          "div",
          { className: "ne-screens-row" },
          el(
            "label",
            {},
            tick,
            el("span", { textContent: s.name }),
            el("small", { textContent: `${s.w} × ${s.h}${s.here ? " · editing here" : ""}` })
          )
        );
        if (s.on && s.shown)
          row.append(el("small", { className: "ne-screens-shown", textContent: "showing" }));
        else if (s.on && !s.here) {
          const show = el("button", { type: "button", className: "pbtn", textContent: "Show" });
          show.title = "Make this the panel that screen draws";
          show.addEventListener("click", async () => {
            show.disabled = true;
            const got = await send(s.show_url, {});
            status(
              got?.ok ? `${s.name} draws it from its next check-in.` : "Could not show it there."
            );
            load();
          });
          row.append(show);
        }
        if (s.on && !s.here)
          row.append(
            el("a", {
              className: "pbtn",
              href: s.url,
              textContent: "Edit there",
              title: "Open this panel as that screen draws it",
            })
          );
        return row;
      })
    );
    if (!screens.some((s) => !s.here))
      list.append(
        el("p", {
          className: "ne-screens-hint",
          textContent: "No other screen can draw a control panel yet.",
        })
      );
  };
  async function load() {
    const resp = await fetch(root.dataset.screensUrl, { credentials: "same-origin" });
    const got = resp.ok ? await resp.json() : null;
    if (got?.ok) draw(got.screens);
  }
  $("screens").addEventListener("click", async () => {
    await load();
    dialog.showModal();
  });
}
// Demo: touches played on the real screen, for filming it. The server lets
// it for an hour at a time (app/native_demo.py), since the presses are real.
// A script is played whole, a click on the preview is sent as it is made, or
// written into the script with the time since the first one.
{
  const dialog = $("demo-dialog"),
    on = $("demo-on"),
    body = $("demo-body"),
    script = $("demo-script"),
    said = $("demo-said"),
    live = $("demo-live"),
    record = $("demo-record");
  const KEY = `tesserae.native.demo.${root.dataset.deviceId}.${root.dataset.panelId}`;
  let recordedFrom = 0;
  const send = async (url, payload) => {
    const resp = await fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    return { ok: resp.ok, ...(await resp.json().catch(() => ({}))) };
  };
  const show = (state) => {
    on.checked = state.minutes > 0;
    body.disabled = !on.checked;
    $("demo-left").textContent = on.checked
      ? `on for ${state.minutes} more minute${state.minutes === 1 ? "" : "s"}`
      : "";
    $("demo-size").textContent = `${state.w} by ${state.h}`;
    if (on.checked && !state.connected) said.textContent = "The screen is not connected.";
    if (!on.checked) live.checked = record.checked = false;
  };
  const load = async () => {
    const resp = await fetch(root.dataset.demoStateUrl, { credentials: "same-origin" });
    if (resp.ok) show(await resp.json());
  };
  const play = async (payload, done) => {
    const got = await send(root.dataset.demoPlayUrl, { ...payload, mark: $("demo-mark").checked });
    said.textContent = got.ok ? done(got) : (got.error ?? "It could not be played.");
    if (!got.ok) load();
    return got.ok;
  };
  const tryOn = () => {
    const box = $("try");
    if (!box.checked) {
      box.checked = true;
      box.dispatchEvent(new Event("change"));
    }
  };
  try {
    script.value = localStorage.getItem(KEY) ?? "";
  } catch {
    /* private browsing: the script lasts for this page */
  }
  script.addEventListener("input", () => {
    try {
      localStorage.setItem(KEY, script.value);
    } catch {
      /* as above */
    }
  });
  $("demo").addEventListener("click", async () => {
    said.textContent = "";
    await load();
    dialog.show();
  });
  on.addEventListener("change", async () => {
    said.textContent = "";
    show(await send(root.dataset.demoUrl, { on: on.checked }));
  });
  live.addEventListener("change", () => live.checked && tryOn());
  record.addEventListener("change", () => {
    recordedFrom = 0;
    if (record.checked) tryOn();
  });
  $("demo-play").addEventListener("click", () =>
    play({ script: script.value }, (got) =>
      got.touches
        ? `Playing ${got.touches} press${got.touches === 1 ? "" : "es"} over ${got.seconds.toFixed(1)} s.`
        : "Nothing to play: the script is empty."
    )
  );
  $("demo-stop").addEventListener("click", () => play({ touches: [] }, () => "Stopped."));
  onPress = (from, to, ms, at) => {
    if (!on.checked || (!live.checked && !record.checked)) return;
    const moved = Math.hypot(to[0] - from[0], to[1] - from[1]) > 12;
    const length = Math.max(90, Math.min(10000, Math.round(ms)));
    if (live.checked)
      play(
        {
          touches: [
            {
              at: 0,
              ms: length,
              x: from[0],
              y: from[1],
              x2: moved ? to[0] : from[0],
              y2: moved ? to[1] : from[1],
            },
          ],
        },
        () => (moved ? "Swiped on the screen." : "Pressed the screen.")
      );
    if (record.checked) {
      recordedFrom ||= at;
      const t = ((at - recordedFrom) / 1000).toFixed(1),
        secs = (length / 1000).toFixed(1);
      const line = moved
        ? `${t} swipe ${from[0]} ${from[1]} ${to[0]} ${to[1]} ${secs}`
        : length > 450
          ? `${t} hold ${from[0]} ${from[1]} ${secs}`
          : `${t} tap ${from[0]} ${from[1]}`;
      script.value += (script.value && !script.value.endsWith("\n") ? "\n" : "") + line + "\n";
      script.dispatchEvent(new Event("input"));
    }
  };
}
// Share: this panel out as a file, and one somebody shared in. A shared panel
// names nothing in Home Assistant (the server puts a stand-in for each thing,
// app/native_share.py), so adding one asks which of this home's things each
// stand-in is, from the entities the editor already has.
{
  const dialog = $("share-dialog"),
    download = $("share-download"),
    pictures = $("share-pictures"),
    file = $("share-file"),
    found = $("share-found"),
    things = $("share-things"),
    error = $("share-error");
  let shared = null;
  const WORDS = {
    light: "light",
    switch: "switch",
    sensor: "sensor",
    binary_sensor: "sensor that is on or off",
    camera: "camera",
    climate: "heating or cooling",
    cover: "blind or door",
    media_player: "player",
    lock: "lock",
    fan: "fan",
    scene: "scene",
    script: "script",
    vacuum: "vacuum",
    weather: "weather",
    person: "person",
    input_boolean: "switch you made",
    input_number: "number you made",
  };
  const href = () =>
    root.dataset.shareUrl +
    (pictures.checked ? (root.dataset.shareUrl.includes("?") ? "&" : "?") + "pictures=1" : "");
  const fail = (message) => {
    error.textContent = message;
    error.hidden = !message;
  };
  pictures.addEventListener("change", () => {
    download.href = href();
    $("share-code-box").hidden = true;
  });
  // A code to scan: the file behind a link that lasts an hour, drawn as a QR
  // code with the library the canvas editor already carries.
  $("share-code").addEventListener("click", async () => {
    if (savedMark === "0" || dirty())
      return fail("Save first: the file is made from the saved panel.");
    const url = root.dataset.shareLinkUrl + (pictures.checked ? "&pictures=1" : "");
    const resp = await fetch(url, { method: "POST", credentials: "same-origin" });
    const got = await resp.json().catch(() => ({}));
    if (!resp.ok || !got.ok) return fail("The link could not be made.");
    if (!window.qrcode)
      await new Promise((done, failed) => {
        const tag = document.createElement("script");
        tag.src = root.dataset.qrcodeSrc;
        tag.onload = done;
        tag.onerror = failed;
        document.head.append(tag);
      }).catch(() => {});
    const box = $("share-qr");
    if (window.qrcode) {
      const code = window.qrcode(0, "M");
      code.addData(got.url);
      code.make();
      box.innerHTML = code.createSvgTag({ cellSize: 5, margin: 3, scalable: true });
    } else box.textContent = "";
    $("share-code-url").textContent = got.url;
    $("share-code-box").hidden = false;
  });
  download.addEventListener("click", (e) => {
    if (savedMark === "0" || dirty()) {
      e.preventDefault();
      status("Save first: the file is made from the saved panel.");
      dialog.close();
    }
  });
  $("share").addEventListener("click", () => {
    download.href = href();
    $("share-code-box").hidden = true;
    shared = null;
    found.hidden = true;
    file.value = "";
    fail("");
    dialog.showModal();
  });
  file.addEventListener("change", async () => {
    const chosen = file.files?.[0];
    found.hidden = true;
    fail("");
    if (!chosen) return;
    const text = await chosen.text();
    const resp = await fetch(root.dataset.shareReadUrl, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: text,
    });
    const got = await resp.json().catch(() => ({}));
    if (!resp.ok || !got.ok) return fail(got.error ?? "That file could not be read.");
    shared = JSON.parse(text);
    $("share-name").textContent = got.name;
    const notes = [];
    if (got.made_for)
      notes.push(
        got.fits
          ? `Made for a ${got.made_for}, like this one.`
          : `Made for a ${got.made_for}. This screen is ${got.this_screen}, so it may need rearranging.`
      );
    if (got.pictures)
      notes.push(`Comes with ${got.pictures} picture${got.pictures === 1 ? "" : "s"}.`);
    if (got.left_out)
      notes.push(
        `${got.left_out} picture${got.left_out === 1 ? " was" : "s were"} not sent with it. Upload your own in their place.`
      );
    if (got.widgets_missing?.length)
      notes.push(`Uses widgets this server does not have: ${got.widgets_missing.join(", ")}.`);
    if (got.dashboards)
      notes.push(
        "Shows a dashboard of the sender's as a picture. Point that at one of yours in the editor."
      );
    $("share-notes").replaceChildren(...notes.map((n) => el("li", { textContent: n })));
    $("share-things-title").hidden = !got.things.length;
    things.replaceChildren(
      ...got.things.map((thing, i) => {
        const mine = ha.entities.filter((e) => e.domain === thing.domain);
        const pick = el(
          "select",
          { name: thing.id },
          el("option", {
            value: "",
            textContent: mine.length ? "Choose later" : "None of this kind here",
          }),
          ...mine.map((e) => el("option", { value: e.entity_id, textContent: e.name }))
        );
        pick.dataset.neShareThing = thing.id;
        const word = WORDS[thing.domain] ?? thing.domain.replaceAll("_", " ");
        const nth = got.things.slice(0, i).filter((t) => t.domain === thing.domain).length + 1;
        return el(
          "label",
          { className: "ne-share-thing" },
          el(
            "span",
            {},
            el("b", {
              textContent: `A ${word}${got.things.filter((t) => t.domain === thing.domain).length > 1 ? " (" + nth + ")" : ""}`,
            }),
            el("small", {
              textContent: thing.used_for.length ? "used for " + thing.used_for.join(", ") : "",
            })
          ),
          pick
        );
      })
    );
    if (got.things.length && !ha.entities.length)
      things.prepend(
        el("p", {
          className: "ne-screens-hint",
          textContent:
            "Home Assistant is not connected here, so there is nothing to choose from. The panel can still be added and each tile given a thing later.",
        })
      );
    found.hidden = false;
  });
  $("share-add").addEventListener("click", async () => {
    if (!shared) return;
    const picks = {};
    for (const pick of things.querySelectorAll("select"))
      if (pick.value) picks[pick.name] = pick.value;
    $("share-add").disabled = true;
    const resp = await fetch(root.dataset.shareAddUrl, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ shared, things: picks }),
    });
    const got = await resp.json().catch(() => ({}));
    $("share-add").disabled = false;
    if (!resp.ok || !got.ok) return fail(got.error ?? "It could not be added.");
    window.location.href = got.url;
  });
}
$("enabled").addEventListener("change", async (e) => {
  const input = e.target;
  const enabled = input.checked;
  if (enabled && (dirty() || savedMark === "0")) {
    input.checked = false;
    status("Save your changes before turning this panel on.");
    return;
  }
  input.disabled = true;
  try {
    const resp = await fetch(urls.enabled, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled }),
    });
    if (!resp.ok || !(await resp.json()).ok) throw new Error();
    status(
      enabled
        ? "On. The screen draws this panel from its next check-in."
        : "Off. The screen goes back to dashboards at its next check-in."
    );
  } catch {
    input.checked = !enabled;
    status("Could not change that. Check your connection.");
  } finally {
    input.disabled = false;
  }
});
$("tint").addEventListener("change", (e) => change(() => (doc.accent = e.target.value)));
$("tint-reset").addEventListener("click", () => change(() => delete doc.accent));
$("icons").addEventListener("change", (e) =>
  change(() => {
    if (e.target.value === "regular") doc.icons = "regular";
    else delete doc.icons;
  })
);
$("undo").addEventListener("click", undo);
$("redo").addEventListener("click", redo);
// A Tesserae theme reaches the screen as a palette: its colours, read off a probe
// element that carries the theme, as the themes page does.
function paletteOf(themeId, accent) {
  const probe = document.body.appendChild(el("div", { hidden: true }));
  probe.dataset.theme = themeId;
  const style = getComputedStyle(probe),
    pen = document.createElement("canvas").getContext("2d");
  const hex = (name) => {
    const raw = style.getPropertyValue(name).trim();
    if (!raw) return null;
    pen.fillStyle = "#000";
    pen.fillStyle = raw;
    return /^#[0-9a-f]{6}$/i.test(pen.fillStyle) ? pen.fillStyle : null;
  };
  const palette = {
    page: hex("--bg"),
    card: hex("--surface"),
    card_down: hex("--surface-sunken"),
    text: hex("--text-primary"),
    muted: hex("--text-muted"),
    line: hex("--edge"),
    accent: hex(`--accent-${accent}`),
    on_accent: hex("--on-accent"),
  };
  probe.remove();
  for (const key of Object.keys(palette)) if (!palette[key]) delete palette[key];
  return palette.page && palette.text ? palette : null;
}

function applyTheme(value, accent) {
  change(() => {
    delete doc.palette;
    delete doc.theme_id;
    delete doc.theme_accent;
    if (value.startsWith("=")) {
      doc.theme = value.slice(1);
      return;
    }
    const palette = paletteOf(value, accent);
    if (!palette) return status("That theme has no colours this page can read.");
    delete doc.theme;
    doc.theme_id = value;
    doc.theme_accent = accent;
    doc.palette = palette;
  });
}
$("theme").addEventListener("change", (e) =>
  applyTheme(e.target.value, Number($("accent").value) || 1)
);
$("accent").addEventListener("change", (e) => {
  if (doc.theme_id) applyTheme(doc.theme_id, Number(e.target.value));
});
$("wake").addEventListener("change", (e) =>
  change(() => {
    if (e.target.value) doc.wake_every = Number(e.target.value);
    else delete doc.wake_every;
  })
);
$("rest").addEventListener("change", (e) =>
  change(() => {
    const after = Number(e.target.value);
    const rest = { ...(doc.rest ?? {}) };
    if (after) Object.assign(rest, { after, level: rest.level ?? 30 });
    else {
      delete rest.after;
      delete rest.level;
      delete rest.off_after;
    }
    if (Object.keys(rest).length) doc.rest = rest;
    else delete doc.rest;
  })
);
$("night").addEventListener("change", (e) =>
  change(() => {
    const rest = { ...(doc.rest ?? {}) };
    if (e.target.value === "dim")
      rest.night = { from: "22:00", to: "07:00", after: 15, level: 5, awake: 60 };
    else if (e.target.value === "off")
      rest.night = { from: "22:00", to: "07:00", after: 15, level: 0, awake: 40 };
    else delete rest.night;
    if (Object.keys(rest).length) doc.rest = rest;
    else delete doc.rest;
  })
);
// What the device's own buttons do ("keys" on the scene). A button the scene
// does not name keeps what it always did, which is the first choice here.
const KEYS = [
  ["left", "Previous page"],
  ["right", "Next page"],
  ["refresh", "Nothing"],
];
const KEY_PAGES = { prev: "Previous page", next: "Next page", home: "First page" };
const KEY_SERVICES = {
  scene: "scene.turn_on",
  script: "script.turn_on",
  button: "button.press",
  input_button: "input_button.press",
  automation: "automation.trigger",
};
function keyChoice(spec) {
  if (spec === undefined) return "";
  if (!spec || typeof spec !== "object") return "none";
  if (typeof spec.action === "string" && !spec.do && spec.page === undefined)
    return `action:${spec.action}`;
  if (typeof spec.page === "string" && !spec.do && !spec.action)
    return KEY_PAGES[spec.page] ? `page:${spec.page}` : `to:${spec.page}`;
  return "own";
}
function drawKeys() {
  const keys = doc.keys && typeof doc.keys === "object" ? doc.keys : {};
  for (const [name, usual] of KEYS) {
    const select = $(`key-${name}`),
      now = keyChoice(keys[name]),
      options = [new Option(usual, "")];
    if (usual !== "Nothing") options.push(new Option("Nothing", "none"));
    for (const [to, says] of Object.entries(KEY_PAGES))
      if (says !== usual) options.push(new Option(says, `page:${to}`));
    for (const [i, p] of doc.pages.entries())
      if (p.id && !p.detail) options.push(new Option(`Go to ${pageName(p, i)}`, `to:${p.id}`));
    if (now.startsWith("action:")) {
      const spec = doc.actions?.[keys[name].action];
      options.push(new Option(`Switches ${spec?.entity_id ?? keys[name].action}`, now));
    }
    if (now === "own") options.push(new Option("As the scene JSON says", "own"));
    options.push(new Option("Something in Home Assistant…", "ha"));
    select.replaceChildren(...options);
    select.value = now;
  }
}
for (const [name] of KEYS) {
  $(`key-${name}`).addEventListener("change", async (e) => {
    const value = e.target.value,
      own = `key.${name}`;
    let entity = null;
    if (value === "ha") {
      entity = await pickEntity(null, "What this button switches", {
        accept: (e) => accepts("toggle", e) || accepts("button", e),
      });
      if (!entity) return drawKeys();
    }
    change(() => {
      const keys = { ...(doc.keys ?? {}) };
      if (value !== `action:${own}`) delete doc.actions?.[own];
      if (value === "") delete keys[name];
      else if (value === "none") keys[name] = false;
      else if (value.startsWith("page:")) keys[name] = { page: value.slice(5) };
      else if (value.startsWith("to:")) keys[name] = { page: value.slice(3) };
      else if (entity) {
        doc.actions ??= {};
        doc.actions[own] = {
          ha: KEY_SERVICES[entity.domain] ?? "homeassistant.toggle",
          entity_id: entity.entity_id,
        };
        keys[name] = { action: own };
      }
      if (Object.keys(keys).length) doc.keys = keys;
      else delete doc.keys;
    });
  });
}
// A picture sent to the screen from the Send page ("sent" on the scene): how
// long it stays over the panel and which touch puts it away. The usual, a
// minute and a tap, is left out of the scene.
function drawSent() {
  const rules = doc.sent && typeof doc.sent === "object" ? doc.sent : {},
    stays = String(Number.isFinite(Number(rules.for)) ? Math.round(Number(rules.for)) : 60),
    select = $("sent-for");
  select.querySelector("[data-own]")?.remove();
  if (![...select.options].some((o) => o.value === stays)) {
    const own = new Option(`${stays} seconds`, stays);
    own.dataset.own = "";
    select.add(own);
  }
  select.value = stays;
  $("sent-close").value = ["double", "none"].includes(rules.close) ? rules.close : "tap";
  // Something has to end it: with no closing touch it cannot stay until closed.
  select.querySelector('option[value="0"]').disabled = $("sent-close").value === "none";
}
function setSent() {
  change(() => {
    const close = $("sent-close").value;
    let stays = Number($("sent-for").value);
    if (!stays && close === "none") stays = 60;
    const rules = {};
    if (stays !== 60) rules.for = stays;
    if (close !== "tap") rules.close = close;
    if (Object.keys(rules).length) doc.sent = rules;
    else delete doc.sent;
  });
}
$("sent-for").addEventListener("change", setSent);
$("sent-close").addEventListener("change", setSent);
// What is shown over every page while something in the house is on.
function drawAlerts() {
  const list = Array.isArray(doc.alerts) ? doc.alerts : [];
  $("alerts").replaceChildren(
    ...list.map((alert, i) =>
      el(
        "div",
        { className: "ne-stack-row ne-alert-row" },
        el("input", {
          type: "text",
          value: alert.title ?? "",
          placeholder: "What it says",
          "aria-label": "What the alert says",
          onchange: (e) => change(() => (alert.title = e.target.value)),
        }),
        el(
          "select",
          {
            "aria-label": "How it is shown",
            value: alert.kind === "page" ? "page" : "banner",
            onchange: (e) =>
              change(() => {
                if (e.target.value === "page") alert.kind = "page";
                else delete alert.kind;
              }),
          },
          el("option", { value: "banner", textContent: "Banner", selected: alert.kind !== "page" }),
          el("option", {
            value: "page",
            textContent: "Whole screen",
            selected: alert.kind === "page",
          })
        ),
        el(
          "button",
          {
            type: "button",
            title: "Remove this alert",
            onclick: () =>
              change(() => {
                doc.alerts.splice(i, 1);
                if (!doc.alerts.length) delete doc.alerts;
                // Its value goes with it, unless something else still reads it.
                if (!JSON.stringify(doc.pages).includes(`"${alert.while}"`)) {
                  delete doc.sources[alert.while];
                  delete doc.data[alert.while];
                }
              }),
          },
          phIcon("x")
        )
      )
    )
  );
}
const ALERT_ICONS = {
  lock: "lock-open",
  cover: "garage",
  alarm_control_panel: "warning",
  timer: "timer",
};
$("alert-add").addEventListener("click", async () => {
  const entity = await pickEntity(null, "Alert while this is on");
  if (!entity) return;
  change(() => {
    let n = 1;
    while (doc.sources[`alert_${n}`] || doc.data[`alert_${n}`] !== undefined) n++;
    const key = `alert_${n}`;
    const rule = liveRules(entity)[0]?.spec ?? { on_states: ["on"] };
    doc.sources[key] = { ha: entity.entity_id, ...rule };
    doc.data[key] = false;
    doc.alerts = [
      ...(Array.isArray(doc.alerts) ? doc.alerts : []),
      {
        while: key,
        icon: ALERT_ICONS[entity.domain] ?? "bell",
        title: entity.name || entity.entity_id,
      },
    ];
  });
});
// A doorbell: while the bell (or a person at the door) is on, the camera has
// the whole screen, playing, with what it is across the foot. A tap puts it
// away; so does a minute and a half. With a lock chosen there is a key to
// open the door, which asks before it does.
$("doorbell-add").addEventListener("click", async () => {
  const bell = await pickEntity(
    ["binary_sensor", "event", "input_boolean"],
    "The doorbell, or who is at the door"
  );
  if (!bell) return;
  const camera = await pickEntity(["camera"], "The camera to show", {
    accept: (e) => e.domain === "camera",
  });
  if (!camera) return;
  const lock = await pickEntity(["lock"], "A lock to open from here (close this to have none)", {
    accept: (e) => e.domain === "lock",
  });
  change(() => {
    let n = 1;
    while (doc.sources[`bell_${n}`] || doc.data[`bell_${n}`] !== undefined) n++;
    const key = `bell_${n}`,
      cam = `bell_${n}_cam`;
    const rule = liveRules(bell)[0]?.spec ?? { on_states: ["on"] };
    doc.sources[key] = { ha: bell.entity_id, ...rule, linger: 20 };
    doc.data[key] = false;
    doc.sources[cam] = { picture: { ha: camera.entity_id }, every: 30 };
    const bar = Math.round(H * 0.2);
    const children = [
      { type: "image", bind: cam, live: 10, frame: false, x: 0, y: 0, w: W, h: H },
      { type: "box", x: 0, y: H - bar, w: W, h: bar, fill: "#05070A", fill_opa: 72 },
      {
        type: "icon",
        icon: "bell-ringing",
        size: 30,
        color: "#FFFFFF",
        x: 22,
        y: H - bar + Math.round(bar / 2) - 15,
      },
      {
        type: "text",
        text: bell.name || "Doorbell",
        font_size: 24,
        color: "#FFFFFF",
        x: 66,
        y: H - bar + Math.round(bar / 2) - 15,
        w: W - 66 - (lock ? bar + 10 : 20),
        h: 32,
      },
    ];
    if (lock) {
      const open = `bell_${n}.open`;
      doc.actions ??= {};
      doc.actions[open] = { ha: "lock.unlock", entity_id: lock.entity_id };
      const side = bar - 20;
      children.push({
        type: "box",
        x: W - side - 12,
        y: H - bar + 10,
        w: side,
        h: side,
        radius: "full",
        fill: "#FFD34D",
        action: open,
        guard: { title: `Open ${lock.name || "the door"}?`, yes: "Open" },
        children: [
          {
            type: "icon",
            icon: "lock-open",
            size: Math.round(side * 0.5),
            color: "#05070A",
            anchor: "center",
            x: 0,
            y: 0,
          },
        ],
      });
    }
    doc.alerts = [
      ...(Array.isArray(doc.alerts) ? doc.alerts : []),
      {
        while: key,
        kind: "page",
        close: "tap",
        for: 90,
        title: bell.name || "Doorbell",
        node: { type: "box", w: W, h: H, children },
      },
    ];
  });
  status("Added. Choose Try panel, then turn on the bell in Home Assistant.");
});
// How the screen hangs: the screen's own setting, kept by the server and told
// to the screen at once. The glass here changes shape with it, so the page is
// opened again; what is unsaved is saved first.
$("turn")?.addEventListener("change", async (e) => {
  if (dirty() && !(await save())) {
    e.target.value = e.target.dataset.previous;
    return;
  }
  const resp = await fetch(root.dataset.turnUrl, {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ turn: Number(e.target.value) }),
  });
  const got = await resp.json().catch(() => ({}));
  if (!resp.ok || !got.ok) return status(got.error ?? "Could not turn the screen.");
  if (dirty()) return status("Screen turned. Save your latest edits before reloading.");
  window.location.reload();
});
$("look").addEventListener("change", (e) =>
  change(() => {
    if (e.target.value === "soft") delete doc.look;
    else doc.look = e.target.value;
  })
);
$("glass").addEventListener("change", async () => {
  if (!(await makeGlass())) return;
  refresh();
  refreshValues();
});
// The screen fits its place on the desk, or is drawn larger and scrolled.
let zoom = 0; // 0 fits
const ZOOMS = [1, 1.25, 1.5, 2, 3];
function setZoom(to) {
  zoom = to;
  const fit = root.querySelector(".ne-fit");
  fit.dataset.zoomed = zoom ? "1" : "0";
  $("glassbox").style.setProperty("--ne-zoom", String(zoom || 1));
  $("zoom-label").textContent = zoom ? Math.round(zoom * 100) + "%" : "Fit";
  $("zoom-fit").classList.toggle("on", !zoom);
  requestAnimationFrame(() => !drag && drawOverlay());
}
$("zoom-in").addEventListener("click", () =>
  setZoom(ZOOMS.find((z) => z > (zoom || 1)) ?? ZOOMS[ZOOMS.length - 1])
);
$("zoom-out").addEventListener("click", () =>
  setZoom([...ZOOMS].reverse().find((z) => z < zoom && z > 1) ?? 0)
);
$("zoom-fit").addEventListener("click", () => setZoom(0));

// Reuse the working renderer. A modal also gives phones and embedded
// browsers without the Fullscreen API a viewport-sized, focus-trapped preview.
const previewDialog = $("focus");
const fitPanel = root.querySelector(".ne-fit");
let returnView = null;
async function openPreview(fullscreen) {
  if (returnView || !doc || !tn) return;
  returnView = { zoom, tryIt, sel, deep, fullscreen: false };
  // The last top-layer element covers earlier ones. Enter browser fullscreen
  // before opening the dialog or Chromium covers the preview with the editor.
  if (fullscreen && !document.fullscreenElement && document.fullscreenEnabled) {
    try {
      await document.documentElement.requestFullscreen();
      returnView.fullscreen = document.fullscreenElement === document.documentElement;
    } catch {
      // The dialog itself still fills the viewport.
    }
  }
  if (!tryIt) $("try").click();
  setZoom(0);
  previewDialog.append(fitPanel);
  previewDialog.showModal();
  canvas.focus();
}
$("expand").onclick = () => openPreview(true);
$("exit").onclick = () => previewDialog.close();
document.addEventListener("fullscreenchange", () => {
  if (returnView?.fullscreen && !document.fullscreenElement) previewDialog.close();
});
previewDialog.oncancel = (e) => {
  if (doc.pages[tn._tnw_page()]?.modal) {
    e.preventDefault();
    tn._tnw_show_page(page);
    wakePreview();
  }
};
previewDialog.onclose = () => {
  const before = returnView;
  returnView = null;
  if (before.fullscreen && document.fullscreenElement) document.exitFullscreen().catch(() => {});
  previewDialog.after(fitPanel);
  if (!before.tryIt && tryIt) $("try").click();
  sel = before.sel;
  deep = before.deep;
  setZoom(before.zoom);
  drawInspector();
  $("expand").focus();
};

$("add-open").addEventListener("click", () => showLeftTab("add"));
$("setup-open").addEventListener("click", () =>
  showLeftTab($("tabs").dataset.tab === "setup" ? "layers" : "setup")
);
for (const back of root.querySelectorAll("[data-ne-pane-back]"))
  back.addEventListener("click", () => showLeftTab("layers"));
function setMode(to) {
  expert = to === "expert";
  root.dataset.mode = expert ? "expert" : "simple";
  for (const b of root.querySelectorAll("[data-ne-mode]"))
    b.setAttribute("aria-pressed", String(b.dataset.neMode === root.dataset.mode));
  try {
    localStorage.setItem(MODE_KEY, root.dataset.mode);
  } catch {
    /* private mode */
  }
}
for (const b of root.querySelectorAll("[data-ne-mode]"))
  b.addEventListener("click", () => setMode(b.dataset.neMode));
setMode(expert ? "expert" : "simple");
$("blank-add").addEventListener("click", () => $("ha-add").click());
$("ha-add").addEventListener("click", async () => {
  const entity = await pickEntity();
  if (entity) addNode(typeFor(entity), null, entity);
});
$("widget-add").addEventListener("click", async () => {
  const chosen = await pickWidgetField();
  if (chosen) addNode(typeForField(chosen), null, null, (node) => showWidget(node, chosen));
});
$("tess-add").addEventListener("click", async () => {
  const chosen = await pickTesserae();
  if (chosen)
    addNode("image", null, null, (node) => {
      showTesserae(node, chosen);
      node.frame = false; // it brings its own look
    });
});
$("orient").addEventListener("change", (e) => {
  history.push(snapshot());
  if (e.target.value === "portrait") doc.orientation = "portrait";
  else delete doc.orientation;
  turnPages();
  sel = -1;
  deep = null;
  reshape();
});

$("json").closest("details").addEventListener("toggle", writeJson);
let jsonTimer = 0;
$("json").addEventListener("input", () => {
  clearTimeout(jsonTimer);
  jsonTimer = setTimeout(() => {
    let parsed;
    try {
      parsed = JSON.parse($("json").value);
    } catch (err) {
      $("error").textContent = "Not JSON: " + err.message;
      return;
    }
    history.push(snapshot());
    doc = parsed;
    normalise();
    sel = -1;
    deep = null;
    reshape();
  }, 400);
});

document.addEventListener("keydown", (e) => {
  const typing =
    e.isComposing ||
    e.target.isContentEditable ||
    e.target.closest?.("input, textarea, select, dialog, [contenteditable]");
  if (
    e.key === "Escape" &&
    tryIt &&
    !e.target.closest?.("dialog") &&
    doc.pages[tn._tnw_page()]?.modal
  ) {
    tn._tnw_show_page(page);
    wakePreview();
    return;
  }
  if (doc && !typing && !tryIt && !deep && grid() && !isSheet(doc.pages[page])) {
    if (e.key === "Escape" && (sel >= 0 || $("tile-tools").style.position)) return selectTiles([]);
    if (e.metaKey || e.ctrlKey) {
      const key = e.key.toLowerCase();
      if (
        key === "a" ||
        (key === "c" && sel >= 0 && !window.getSelection()?.toString()) ||
        (key === "v" && tileClipboard)
      ) {
        e.preventDefault();
        if (e.repeat) return;
        if (key === "a") return selectTiles(kids().map((_, i) => i));
        if (key === "c") return copyTiles();
        return pasteTiles();
      }
    }
  }
  if (
    (e.metaKey || e.ctrlKey) &&
    e.key.toLowerCase() === "d" &&
    !typing &&
    !$("duplicate").hidden
  ) {
    e.preventDefault();
    if (!e.repeat) duplicateSelection();
    return;
  }
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "z" && !typing) {
    e.preventDefault();
    if (e.shiftKey) redo();
    else undo();
  }
  if ((e.key === "Delete" || e.key === "Backspace") && !typing && !tryIt && (sel >= 0 || deep)) {
    e.preventDefault();
    if (group().length) removeGroup();
    else removeSelected();
  }
  // Everything beside the part picked (or on a free page), picked together.
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "a" && !typing && !tryIt) {
    const parent = deep ? deep.slice(0, -1) : grid() ? null : [];
    if (parent && isFree(nodeAt(parent))) {
      e.preventDefault();
      const all = (nodeAt(parent).children ?? []).map((_, i) => [...parent, i]);
      if (all.length) {
        pickDeep(deep ?? all[all.length - 1]);
        many = all.length > 1 ? all : [];
        drawOverlay();
      }
    }
  }
  const nudge = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[
    e.key
  ];
  if (nudge && !typing && !tryIt && sel >= 0 && grid()) {
    e.preventDefault();
    const picked = selection();
    const board = { ...grid(), children: kids().filter((_, i) => !picked.includes(i)) };
    const positions = picked.map((index) => kids()[index].at.map((v, i) => v + nudge[i]));
    if (positions.every((at, i) => fitsGrid(board, at, spanOf(kids()[picked[i]]))))
      change(() => {
        picked.forEach((index, i) => {
          kids()[index].at = positions[i];
        });
        selectedTiles = [...picked];
      });
    else status("That cell is occupied or outside the page.");
    return;
  }
  if (nudge && deep && !typing && isFree(nodeAt(deep.slice(0, -1)))) {
    e.preventDefault();
    const by = e.shiftKey ? 8 : 1,
      parts = (group().length ? group() : [deep]).map((path) => [path, placeOf(path)]);
    if (parts.every(([, at]) => at))
      change(() => {
        for (const [path, at] of parts) {
          const node = nodeAt(path);
          delete node.anchor;
          node.x = at.x + nudge[0] * by;
          node.y = at.y + nudge[1] * by;
        }
      });
  }
  if (e.key === "Escape" && deep && !typing) pickDeep(deep.slice(0, -1));
});
new ResizeObserver(() => {
  if (doc && tn && !drag) drawOverlay();
}).observe(overlay);

$("glass").value = String(kind);
try {
  const initial = await readScene();
  doc = initial.scene;
  savedMark = initial.mark;
} catch (err) {
  status("Could not open this panel. Reload to retry or return to Dashboards.");
  $("save").disabled = true;
  throw err;
}
await makeGlass();
normalise();
savedText = JSON.stringify(doc);
drawPalette();
refresh();
loadEntities(true);
setInterval(() => {
  if (!document.hidden && ha.configured && !$("ha").open && !dragEntity && !dragRoom)
    loadEntities();
}, 15000);
status(""); // the bar said "loading" until the page was here
mapSoon();
await refreshValues();
// A link from Control panels opens the interactive preview without requesting
// browser fullscreen, which requires a direct user gesture in this document.
if (location.hash === "#preview") await openPreview(false);
setInterval(refreshValues, 3000);
// An agent building this panel over MCP: each save of its is taken as it
// lands (the admin shell's follow toast says so, static/agent-follow.js),
// not at the next look three seconds on.
document.addEventListener("tesserae:agent-step", (e) => {
  const step = e.detail ?? {};
  if (step.endpoint !== "native_scene_put" || step.status !== "ok") return;
  if (step.device_id === root.dataset.deviceId && step.panel === root.dataset.panelId)
    refreshValues();
});
requestAnimationFrame(frame);
