import { render } from "preact";
// Boot the theme system early so it applies the right class before the first
// paint (avoids a flash of wrong-theme).
import "./lib/theme";
import { watchMotionPreference } from "./lib/motion";
import { installChunkReload } from "./lib/chunkReload";
import { installSpotlight } from "./components/motion/spotlight";
import "./styles/fonts.css";
import "./styles/tokens.css";
import "./styles/base.css";
import "./styles/shell.css";
// .btn and form controls are used on Home too (not only in the lazy routes).
import "./components/common/inputs.css";
// App AFTER the global sheets: CSS lands in import order, so a component rule
// of equal specificity (e.g. .hv3-on over .btn) wins.
import { App } from "./app";

// Set the reduce-motion html class before first paint so the CSS animation
// gates match the motion preference (default: follow the OS), and keep it so.
watchMotionPreference();
// Recover transparently when a post-deploy stale lazy-chunk fails to load.
installChunkReload();
installSpotlight();

const root = document.getElementById("app");
if (!root) throw new Error("#app missing from index.html");
render(<App />, root);
