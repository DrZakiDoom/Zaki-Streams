import { emptyState, html } from "../ui.js";

export default async function notFound(ctx) {
  ctx.render(emptyState("Page not found", "The page you're looking for doesn't exist.",
    html`<p class="section"><a class="btn btn-primary" href="/" data-link>Back to home</a></p>`));
}
