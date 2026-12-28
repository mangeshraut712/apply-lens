const terms = {
  Kubernetes: "Which workloads run in your clusters today?",
  Kafka: "What events move through Kafka and who owns the pipelines?",
  Terraform: "Which environments does the platform team provision?",
  AWS: "Which AWS services, if any, would I manage in this role?",
  GCP: "Does the team run workloads on GCP or plan to migrate there?",
  Azure: "How much Azure experience do you expect on day one?",
  TypeScript: "Who maintains the SDK and reviews breaking changes?",
  Playwright: "How do you test compatibility with new browser releases?",
};
const product =
  "Use the TypeScript SDK (@solarisdk/browser, @solarisdk/sdk) with Playwright-compatible APIs.";
function choose(term) {
  const seen = product.includes(term);
  document
    .querySelectorAll("button")
    .forEach((b) =>
      b.setAttribute("aria-pressed", String(b.textContent === term)),
    );
  document.querySelector("#topic").textContent = term;
  document.querySelector("#signal").textContent = seen
    ? "Found in the product excerpt"
    : "Only in the job excerpt";
  document.querySelector("#note").textContent = seen
    ? "The captured SDK description names this technology."
    : "The product excerpt leaves this requirement unexplained.";
  document.querySelector("#ask").textContent = terms[term];
}
function excerpt(id, text) {
  const box = document.querySelector(id);
  text.split(/(\b\w+\b)/).forEach((t) => {
    if (!Object.hasOwn(terms, t)) return box.append(t);
    const b = document.createElement("button");
    b.textContent = t;
    b.onclick = () => choose(t);
    box.append(b);
  });
}
excerpt(
  "#posting",
  "Design Kubernetes clusters and Kafka pipelines at global scale … Own Terraform, AWS, GCP, and Azure",
);
excerpt("#product", product);
choose("Kubernetes");
