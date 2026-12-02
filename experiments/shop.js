"use strict";

const query = new URLSearchParams(location.search);
const campaignFields = ["utm_source", "utm_medium", "utm_campaign"];
const fixture = Object.fromEntries(
  ["scenario", "stage", "order_id"].map((key) => [key, query.get(key)])
);
const purchase = document.querySelector("#purchase");
const receipt = document.querySelector("#receipt");
const consentKey = "tracklens_lab_consent";
const campaignKey = "tracklens_lab_campaign";
const campaign = Object.fromEntries(campaignFields.map((key) => [key, query.get(key)]));
const disabledCampaign = Object.fromEntries(campaignFields.map((key) => [key, null]));
const money = new Intl.NumberFormat("fr-FR", { style: "currency", currency: "EUR" });

sessionStorage.setItem(campaignKey, JSON.stringify(campaign));

function showChoice(state) {
  document.querySelector("#cookie-consent").hidden = state !== "pending";
  const choiceStatus = document.querySelector("#choice-status");
  choiceStatus.dataset.state = state;
  const labels = {
    pending: "Mesure facultative en attente de votre choix.",
    granted: "Mesure facultative autorisée.",
    denied: "Mesure facultative refusée."
  };
  choiceStatus.textContent = labels[state];
}

function saveChoice(state) {
  sessionStorage.setItem(consentKey, state);
  showChoice(state);
}

document.querySelector("#reject").addEventListener("click", () => saveChoice("denied"));
document.querySelector("#accept").addEventListener("click", () => saveChoice("granted"));
showChoice(sessionStorage.getItem(consentKey) || "pending");

async function post(path, payload) {
  const result = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload)
  });
  if (!result.ok) throw new Error(`${path} returned ${result.status}`);
  return result;
}

// Each faulty variant changes one part of this receipt-to-measurement path.
async function sendMeasurement(order, consent) {
  const fault = fixture.stage === "before" ? fixture.scenario : null;
  const first = order.transaction_id === "LAB-01";
  const second = order.transaction_id === "LAB-02";
  const ignoreRefusal = fault === "consent" && consent === "denied";
  if ((consent !== "granted" && !ignoreRefusal) || (fault === "missing" && second)) return;

  const attribution = fault === "attribution" && second
    ? disabledCampaign
    : JSON.parse(sessionStorage.getItem(campaignKey));
  const event = {
    ...fixture,
    event_name: "purchase",
    transaction_id: order.transaction_id,
    // The value fault uses the wrong divisor for a minor-unit amount.
    value: order.value_minor / (fault === "value" && first ? 1000 : 100),
    currency: fault === "currency" && first ? "USD" : order.currency,
    consent,
    ...attribution
  };
  await post("/analytics/collect", event);
  if (fault === "duplicate" && first) await post("/analytics/collect", event);
}

purchase.addEventListener("click", async () => {
  purchase.disabled = true;
  const consent = sessionStorage.getItem(consentKey) || "pending";
  try {
    const response = await post("/checkout", { ...fixture, consent });
    const order = await response.json();
    receipt.textContent = `Commande fictive ${order.transaction_id} enregistrée.`;
    await sendMeasurement(order, consent);
    receipt.dataset.state = "complete";
  } catch (error) {
    receipt.textContent = error.message;
    receipt.dataset.state = "error";
  }
});

async function loadProduct() {
  const response = await fetch(`/product?order_id=${encodeURIComponent(fixture.order_id)}`);
  if (!response.ok) throw new Error("Produit de démonstration indisponible.");
  const product = await response.json();
  document.querySelector("#product-name").textContent = product.name;
  document.querySelector("#price").textContent = money.format(product.value_minor / 100);
  purchase.disabled = false;
}

loadProduct().catch((error) => {
  receipt.textContent = error.message;
  receipt.dataset.state = "error";
});
