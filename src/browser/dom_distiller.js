(function () {
  "use strict";

  var snapshotVersion = window.__AI_QA_SNAPSHOT_VERSION__ || 0;
  var mutationVersion = window.__AI_QA_MUTATION_VERSION__ || 0;
  var observerInstalled = false;

  function normalizedText(value) {
    return String(value || "")
      .replace(/\s+/g, " ")
      .trim();
  }

  function escapeXPathLiteral(value) {
    var text = String(value);
    if (text.indexOf("'") === -1) {
      return "'" + text + "'";
    }
    if (text.indexOf('"') === -1) {
      return '"' + text + '"';
    }
    return "concat(" + text.split("'").map(function (part) {
      return "'" + part + "'";
    }).join(", \"'\", ") + ")";
  }

  function hasHiddenOrInertAncestor(element) {
    var node = element;
    while (node && node !== document.documentElement) {
      if (node.hidden || node.inert) {
        return true;
      }
      var nodeStyle = window.getComputedStyle(node);
      if (nodeStyle.display === "none" || nodeStyle.visibility === "hidden" || nodeStyle.visibility === "collapse") {
        return true;
      }
      node = node.parentElement;
    }
    return false;
  }

  function getRole(element) {
    var explicitRole = normalizedText(element.getAttribute("role")).toLowerCase();
    if (explicitRole) {
      return explicitRole;
    }
    var tag = element.tagName.toLowerCase();
    if (tag === "a" && element.hasAttribute("href")) {
      return "link";
    }
    if (tag === "button") {
      return "button";
    }
    if (tag === "input") {
      var type = (element.getAttribute("type") || "text").toLowerCase();
      if (type === "checkbox") {
        return "checkbox";
      }
      if (type === "radio") {
        return "radio";
      }
    }
    if (tag === "select") {
      return "combobox";
    }
    if (tag === "option") {
      return "option";
    }
    if (tag === "textarea") {
      return "textbox";
    }
    if (element.isContentEditable) {
      return "textbox";
    }
    return "";
  }

  function getLabel(element) {
    var ariaLabel = normalizedText(element.getAttribute("aria-label"));
    if (ariaLabel) {
      return ariaLabel;
    }
    var ariaLabelledby = element.getAttribute("aria-labelledby");
    if (ariaLabelledby) {
      var labels = ariaLabelledby.split(/\s+/).map(function (id) {
        var node = document.getElementById(id);
        return node ? normalizedText(node.textContent) : "";
      }).filter(Boolean);
      if (labels.length) {
        return labels.join(" ");
      }
    }
    if (element.labels && element.labels.length) {
      var labelText = Array.prototype.map.call(element.labels, function (label) {
        return normalizedText(label.textContent);
      }).filter(Boolean).join(" ");
      if (labelText) {
        return labelText;
      }
    }
    var text = normalizedText(element.textContent);
    if (text) {
      return text.slice(0, 200);
    }
    var title = normalizedText(element.getAttribute("title"));
    if (title) {
      return title;
    }
    return normalizedText(element.getAttribute("placeholder"));
  }

  function getContextContainer(element) {
    var node = element.parentElement;
    while (node) {
      if (node.matches("form")) {
        return node.id ? "form#" + node.id : "form";
      }
      if (node.matches("section")) {
        return node.id ? "section#" + node.id : "section";
      }
      if (node.matches("[role='dialog'],[aria-modal='true'],main,nav")) {
        return node.tagName.toLowerCase() + (
          node.id ? "#" + node.id : ""
        );
      }
      node = node.parentElement;
    }
    return "";
  }

  function isDynamicId(id) {
    if (!id) {
      return false;
    }
    var patterns = [
      /^ember[0-9]+$/i,
      /^react-?[0-9]+$/i,
      /^mui-[0-9]+(-[0-9]+)*$/i,
      /^:[r0-9]+:$/i,
      /^js-[0-9]+$/i,
      /^[A-Za-z_-]*(?:[0-9]{6,}|[a-f0-9]{12,})[A-Za-z0-9_-]*$/i,
      /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i,
      /^[A-Za-z0-9_-]*(?:hash|generated|random)[A-Za-z0-9_-]*$/i
    ];
    return patterns.some(function (pattern) { return pattern.test(id); });
  }

  function evaluateCount(xpath) {
    try {
      var result = document.evaluate(
        xpath,
        document,
        null,
        XPathResult.ORDERED_NODE_SNAPSHOT_TYPE,
        null
      );
      return result.snapshotLength;
    } catch (error) {
      return 0;
    }
  }

  function buildLocator(element) {
    var tag = element.tagName.toLowerCase();
    var role = getRole(element);
    var accessibleName = getLabel(element);
    var testId = element.getAttribute("data-testid");
    var cyId = element.getAttribute("data-cy");
    var id = element.id;
    var name = element.getAttribute("name");
    var placeholder = element.getAttribute("placeholder");

    var candidates = [];
    if (testId) {
      candidates.push({
        type: "data-testid",
        rule_tier: 1,
        stability_score: "HIGH",
        value: "//*[@data-testid=" + escapeXPathLiteral(testId) + "]"
      });
    }
    if (cyId) {
      candidates.push({
        type: "data-cy",
        rule_tier: 2,
        stability_score: "HIGH",
        value: "//*[@data-cy=" + escapeXPathLiteral(cyId) + "]"
      });
    }
    if (id && !isDynamicId(id)) {
      candidates.push({
        type: "stable_id",
        rule_tier: 3,
        stability_score: "HIGH",
        value: "//*[@id=" + escapeXPathLiteral(id) + "]"
      });
    }
    if (role && accessibleName) {
      candidates.push({
        type: "role_accessible_name",
        rule_tier: 4,
        stability_score: "MEDIUM",
        value: "//" + tag + "[@role=" + escapeXPathLiteral(role) +
          " and @aria-label=" + escapeXPathLiteral(accessibleName) + "]"
      });
    }
    if (name) {
      candidates.push({
        type: "name",
        rule_tier: 5,
        stability_score: "MEDIUM",
        value: "//" + tag + "[@name=" + escapeXPathLiteral(name) + "]"
      });
    }
    if (accessibleName) {
      candidates.push({
        type: "label",
        rule_tier: 6,
        stability_score: "MEDIUM",
        value: "//" + tag + "[normalize-space(.)=" +
          escapeXPathLiteral(accessibleName) + " or @aria-label=" +
          escapeXPathLiteral(accessibleName) + "]"
      });
    }
    if (placeholder) {
      candidates.push({
        type: "placeholder",
        rule_tier: 7,
        stability_score: "LOW",
        value: "//" + tag + "[@placeholder=" + escapeXPathLiteral(placeholder) + "]"
      });
    }
    if (accessibleName) {
      candidates.push({
        type: "normalized_text",
        rule_tier: 8,
        stability_score: "LOW",
        value: "//" + tag + "[normalize-space(.)=" +
          escapeXPathLiteral(accessibleName) + "]"
      });
    }

    for (var index = 0; index < candidates.length; index += 1) {
      var candidate = candidates[index];
      if (evaluateCount(candidate.value) === 1) {
        return candidate;
      }
    }
    return null;
  }

  function getObstruction(element, rect) {
    if (rect.width <= 0 || rect.height <= 0) {
      return {
        obstructed: true,
        reason: "Element has no rendered size"
      };
    }
    var x = rect.left + rect.width / 2;
    var y = rect.top + rect.height / 2;
    var stack = document.elementsFromPoint(x, y);
    if (!stack || !stack.length) {
      return {
        obstructed: true,
        reason: "Element click point has no target"
      };
    }
    if (stack[0] === element || element.contains(stack[0]) || stack[0].contains(element)) {
      return {
        obstructed: false,
        reason: ""
      };
    }
    return {
      obstructed: true,
      reason: "Another element is on top of the click point"
    };
  }

  function isInteractable(element) {
    if (!element || element.nodeType !== 1) {
      return false;
    }
    var tag = element.tagName.toLowerCase();
    var semanticRoles = ["button", "link", "tab", "checkbox", "option", "combobox"];
    var role = getRole(element);
    var qualifies = (
      ["a", "button", "input", "select", "textarea"].indexOf(tag) !== -1 ||
      semanticRoles.indexOf(role) !== -1 ||
      element.isContentEditable ||
      element.getAttribute("contenteditable") === "true"
    );
    if (!qualifies) {
      return false;
    }
    if (hasHiddenOrInertAncestor(element)) {
      return false;
    }
    var style = window.getComputedStyle(element);
    if (
      style.display === "none" ||
      style.visibility === "hidden" ||
      style.visibility === "collapse" ||
      parseFloat(style.opacity || "1") === 0 ||
      style.pointerEvents === "none"
    ) {
      return false;
    }
    if (element.disabled || element.getAttribute("aria-disabled") === "true") {
      return false;
    }
    var rect = element.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) {
      return false;
    }
    return true;
  }

  function distill() {
    var candidates = Array.prototype.slice.call(
      document.querySelectorAll(
        "a,button,input,select,textarea,[role='button'],[role='link'],[role='tab']," +
        "[role='checkbox'],[role='option'],[role='combobox'],[contenteditable='true']"
      )
    );
    var elements = [];
    var seenLocators = {};

    candidates.forEach(function (element) {
      if (!isInteractable(element)) {
        return;
      }
      var rect = element.getBoundingClientRect();
      var obstruction = getObstruction(element, rect);
      var locator = buildLocator(element);
      if (!locator) {
        return;
      }
      if (seenLocators[locator.value]) {
        return;
      }
      seenLocators[locator.value] = true;
      var accessibleName = getLabel(element);
      elements.push({
        id: elements.length,
        tag: element.tagName.toLowerCase(),
        role: getRole(element),
        accessible_name: accessibleName,
        visible_label: getLabel(element),
        context_container: getContextContainer(element),
        "data-testid": element.getAttribute("data-testid"),
        "data-cy": element.getAttribute("data-cy"),
        id_attribute: element.id || null,
        name: element.getAttribute("name"),
        placeholder: element.getAttribute("placeholder"),
        normalized_text: normalizedText(element.textContent),
        locator_type: "xpath",
        locator: locator.value,
        rule_tier: locator.rule_tier,
        stability_score: locator.stability_score,
        visible: true,
        enabled: true,
        unobstructed: !obstruction.obstructed,
        obstruction_reason: obstruction.reason
      });
    });

    window.__AI_QA_SNAPSHOT_VERSION__ = snapshotVersion + 1;
    window.__AI_QA_MUTATION_VERSION__ = mutationVersion;
    return {
      snapshot_id: "page_" + String(window.__AI_QA_SNAPSHOT_VERSION__).padStart(3, "0"),
      mutation_version: mutationVersion,
      elements: elements
    };
  }

  function meaningfulMutation(record) {
    if (record.type === "childList") {
      return (
        record.addedNodes.length > 0 ||
        record.removedNodes.length > 0
      );
    }
    if (record.type === "attributes") {
      var name = record.attributeName;
      return !(
        name === "style" ||
        name === "class" ||
        name === "data-"
      ) && (
        name === "hidden" ||
        name === "inert" ||
        name === "disabled" ||
        name === "aria-disabled" ||
        name === "aria-label" ||
        name === "aria-labelledby" ||
        name === "role" ||
        name === "name" ||
        name === "id" ||
        name === "data-testid" ||
        name === "data-cy" ||
        name === "placeholder"
      );
    }
    return false;
  }

  function installMutationObserver() {
    if (observerInstalled) {
      return {
        installed: true,
        mutation_version: mutationVersion
      };
    }
    var observer = new MutationObserver(function (records) {
      for (var index = 0; index < records.length; index += 1) {
        if (meaningfulMutation(records[index])) {
          mutationVersion += 1;
          window.__AI_QA_MUTATION_VERSION__ = mutationVersion;
          break;
        }
      }
    });
    observer.observe(document.documentElement, {
      subtree: true,
      childList: true,
      characterData: false,
      attributes: true,
      attributeFilter: [
        "hidden", "inert", "disabled", "aria-disabled", "aria-label",
        "aria-labelledby", "role", "name", "id", "data-testid", "data-cy",
        "placeholder", "style", "class"
      ]
    });
    window.__AI_QA_MUTATION_OBSERVER__ = observer;
    observerInstalled = true;
    return {
      installed: true,
      mutation_version: mutationVersion
    };
  }

  function readMutationSignal() {
    return {
      mutation_version: mutationVersion,
      changed: mutationVersion !== snapshotVersion,
      observer_installed: observerInstalled
    };
  }

  window.__AI_QA_DOM_DISTILLER__ = {
    distill: distill,
    installMutationObserver: installMutationObserver,
    readMutationSignal: readMutationSignal
  };

  installMutationObserver();
  return distill();
})();
