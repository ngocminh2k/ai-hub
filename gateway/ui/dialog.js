// The one dialog of the page, shared by everything that asks or tells something.
import { $, button, el } from "./lib.js";

export function mountDialog() {
  const node = $("dialog");
  let end = () => {}; // stops what the open dialog left running
  let opener = "";

  node.addEventListener("close", () => {
    if (node.open) return; // this is told late: opened again meanwhile
    end();
    end = () => {};
    node.replaceChildren();
    // polling may have rebuilt the button that opened the dialog
    if (opener && document.activeElement === document.body) document.querySelector(`[data-f="${CSS.escape(opener)}"]`)?.focus();
  });
  return {
    node,
    open(stop = () => {}) {
      end();
      end = stop;
      if (node.open) return;
      opener = document.activeElement?.dataset.f || "";
      node.showModal();
    },
    fill(title, ...content) {
      node.replaceChildren(el("h2", { id: "dialog-title", tabIndex: -1 }, title), ...content.flat(Infinity).filter(Boolean));
      node.querySelector("h2").focus();
    },
    shut() { if (node.open) node.close(); },
    closer: (word = "Đóng") => button(word, () => node.close()),
  };
}
