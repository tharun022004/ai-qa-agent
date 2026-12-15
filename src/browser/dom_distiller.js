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
      if (node.hidden || node.inert || node.getAttribute("aria-hidden") === "true") {
        return true;
      }
      var nodeStyle = window.getComputedStyle(node);
      if (
        nodeStyle.display === "none" ||
        nodeStyle.visibility === "hidden" ||
        nodeStyle.visibility === "collapse" ||
        parseFloat(nodeStyle.opacity || "1") === 0
      ) {
        return true;
      }
      node = node.parentElement;
    }
    return false;
  }

  function isVisibleModalContainer(modal) {
    if (!modal || modal.nodeType !== 1) {
      return false;
    }
    if (hasHiddenOrInertAncestor(modal)) {
      return false;
    }
    var style = window.getComputedStyle(modal);
    if (
      style.display === "none" ||
      style.visibility === "hidden" ||
      style.visibility === "collapse" ||
      parseFloat(style.opacity || "1") === 0
    ) {
      return false;
    }
    var rect = modal.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) {
      return false;
    }
    var overlapsViewport = (
      rect.right > 0 &&
      rect.bottom > 0 &&
      rect.left < window.innerWidth &&
      rect.top < window.innerHeight
    );
    return overlapsViewport;
  }

  function getActiveModalRoots(interactableElements) {
    var modalNodes = Array.prototype.slice.call(
      document.querySelectorAll("[role='dialog'],[aria-modal='true'],dialog[open]")
    );
    return modalNodes.filter(function (modal) {
      if (!isVisibleModalContainer(modal)) {
        return false;
      }
      return interactableElements.some(function (element) {
        return modal.contains(element);
      });
    });
  }

  function getStateFlags(element, activeModalRoots) {
    var inModal = activeModalRoots.some(function (modal) {
      return modal.contains(element);
    });
    return {
      checked: Boolean(element.checked) || element.getAttribute("aria-checked") === "true",
      selected: Boolean(element.selected) || element.getAttribute("aria-selected") === "true",
      expanded: element.getAttribute("aria-expanded") === "true",
      in_modal: inModal,
      required: Boolean(element.required) || element.getAttribute("aria-required") === "true",
      disabled: Boolean(element.disabled) || element.getAttribute("aria-disabled") === "true"
    };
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
      if (["button", "submit", "reset"].indexOf(type) !== -1) {
        return "button";
      }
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
    var tag = element.tagName.toLowerCase();
    var inputType = tag === "input"
      ? (element.getAttribute("type") || "text").toLowerCase()
      : "";
    var isInputButton = tag === "input" &&
      ["button", "submit", "reset"].indexOf(inputType) !== -1;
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
    if (isInputButton) {
      var value = normalizedText(element.getAttribute("value"));
      if (value) {
        return value;
      }
      var buttonTitle = normalizedText(element.getAttribute("title"));
      if (buttonTitle) {
        return buttonTitle;
      }
      if (inputType === "submit") {
        return "Submit";
      }
      if (inputType === "reset") {
        return "Reset";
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
    var isTextEntry = tag === "textarea" ||
      (tag === "input" && ["text", "search"].indexOf(inputType) !== -1);
    if (isTextEntry) {
      var placeholder = normalizedText(element.getAttribute("placeholder"));
      if (placeholder) {
        return placeholder;
      }
      var title = normalizedText(element.getAttribute("title"));
      if (title) {
        return title;
      }
      var staticValue = normalizedText(element.getAttribute("value"));
      if (staticValue) {
        return staticValue;
      }
      var identifiers = [
        element.getAttribute("name"),
        element.id
      ];
      for (var index = 0; index < identifiers.length; index += 1) {
        var identifier = identifiers[index];
        if (!identifier || isDynamicId(identifier)) {
          continue;
        }
        return normalizedText(identifier
          .replace(/([a-z0-9])([A-Z])/g, "$1 $2")
          .replace(/[_-]+/g, " ")
          .replace(/\s+/g, " ")
          .replace(/^\w/, function (character) {
            return character.toUpperCase();
          }));
      }
      return "";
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

  function getItemContext(element, ownLabel) {
    var stopTags = ["main", "body", "table", "form"];
    var semanticSelector = "tr,li,article,[role='row'],[role='listitem']";
    var container = element.parentElement;
    var node = container;

    while (node && node !== document.documentElement) {
      if (stopTags.indexOf(node.tagName.toLowerCase()) !== -1) {
        break;
      }
      if (node.matches(semanticSelector)) {
        container = node;
        break;
      }
      node = node.parentElement;
    }

    if (!node || node === document.documentElement || !node.matches(semanticSelector)) {
      container = element.parentElement;
      for (var depth = 0; container && depth < 5; depth += 1) {
        var tag = container.tagName.toLowerCase();
        if (stopTags.indexOf(tag) !== -1) {
          break;
        }

        var parent = container.parentElement;
        if (parent) {
          var classPattern = Array.prototype.join.call(
            Array.prototype.slice.call(container.classList).sort(),
            "."
          );
          var matchingSiblings = Array.prototype.filter.call(
            parent.children,
            function (sibling) {
              var siblingPattern = Array.prototype.join.call(
                Array.prototype.slice.call(sibling.classList).sort(),
                "."
              );
              return (
                sibling.tagName === container.tagName &&
                siblingPattern === classPattern
              );
            }
          );
          if (matchingSiblings.length > 1) {
            break;
          }
        }
        container = parent;
      }
    }

    if (!container) {
      return "";
    }

    var ownText = normalizedText(ownLabel);
    var descriptiveElements = container.querySelectorAll(
      "h1,h2,h3,h4,h5,h6,[role='heading']," +
      "[data-test*='name'],[data-test*='title'],[class*='title']," +
      "[class*='name'],td,th,a"
    );
    for (var index = 0; index < descriptiveElements.length; index += 1) {
      var candidate = descriptiveElements[index];
      if (candidate === element || element.contains(candidate)) {
        continue;
      }
      var text = normalizedText(candidate.textContent);
      if (!text || text === ownText) {
        continue;
      }
      return normalizedText(text.replace(/\|/g, " ")).slice(0, 60);
    }
    return "";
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

  function getLandmark(element) {
    var roleLandmarks = {
      banner: "header",
      navigation: "nav",
      main: "main",
      complementary: "sidebar",
      contentinfo: "footer"
    };
    var node = element;
    while (node && node !== document.documentElement) {
      var tag = node.tagName.toLowerCase();
      if (["header", "nav", "main", "footer"].indexOf(tag) !== -1) {
        return tag;
      }
      if (tag === "aside") {
        return "sidebar";
      }
      var role = normalizedText(node.getAttribute("role")).toLowerCase();
      if (roleLandmarks[role]) {
        return roleLandmarks[role];
      }
      var classes = Array.prototype.slice.call(node.classList || [])
        .map(function (className) {
          return className.toLowerCase();
        });
      if (classes.some(function (className) {
        return /sidebar|category-navigation|block-category-navigation/.test(className);
      })) {
        return "sidebar";
      }
      if (classes.some(function (className) {
        return /top-menu|header-menu|primary-menu|main-menu|navigation/.test(className);
      })) {
        return "nav";
      }
      if (classes.some(function (className) {
        return /footer|tag-cloud/.test(className);
      })) {
        return "footer";
      }
      if (classes.some(function (className) {
        return /header/.test(className);
      })) {
        return "header";
      }
      node = node.parentElement;
    }
    return "";
  }

  function installNavigationProtection() {
    if (window.__AI_QA_NAVIGATION_PROTECTION_INSTALLED__) {
      return;
    }
    var allowedDomains = Array.isArray(window.__AI_QA_ALLOWED_DOMAINS__)
      ? window.__AI_QA_ALLOWED_DOMAINS__.map(function (domain) {
        return String(domain).toLowerCase();
      })
      : [];

    document.addEventListener("click", function (event) {
      var target = event.target;
      if (target && target.nodeType !== 1) {
        target = target.parentElement;
      }
      var anchor = target && target.closest ? target.closest("a[href]") : null;
      if (!anchor) {
        return;
      }

      var href = normalizedText(anchor.getAttribute("href"));
      if (!href || href.charAt(0) === "#") {
        return;
      }

      var allowed = false;
      try {
        var destination = new URL(href, window.location.href);
        allowed = (
          (destination.protocol === "http:" || destination.protocol === "https:") &&
          (
            destination.origin === window.location.origin ||
            allowedDomains.indexOf(destination.hostname.toLowerCase()) !== -1
          )
        );
      } catch (error) {
        allowed = false;
      }

      if (!allowed) {
        event.preventDefault();
        event.stopImmediatePropagation();
      }
    }, true);
    window.__AI_QA_NAVIGATION_PROTECTION_INSTALLED__ = true;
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

  function isStableStructuralClass(className) {
    if (
      !className ||
      isDynamicId(className) ||
      /(?:__|--)[A-Za-z0-9_-]{5,}$/.test(className)
    ) {
      return false;
    }
    return /^(?:header|top|nav|main|aside|sidebar|side|footer|category|content|block|search|site|global|utility|primary|form|toolbar)(?:[-_][A-Za-z0-9]+)+$|^sidebar$/i
      .test(className);
  }

  function scopedLabelLocator(element, label) {
    var tag = element.tagName.toLowerCase();
    var labelLiteral = escapeXPathLiteral(label);
    var inputType = tag === "input"
      ? normalizedText(element.getAttribute("type") || "text").toLowerCase()
      : "";
    var nameMatches = [
      "normalize-space(.)=" + labelLiteral,
      "@aria-label=" + labelLiteral
    ];
    if (tag === "input" || tag === "textarea") {
      nameMatches.push("@value=" + labelLiteral);
      nameMatches.push("@title=" + labelLiteral);
    }
    var targetPredicate = nameMatches.join(" or ");
    var inputTypePredicate = tag === "input"
      ? "translate(@type,'ABCDEFGHIJKLMNOPQRSTUVWXYZ'," +
        "'abcdefghijklmnopqrstuvwxyz')=" + escapeXPathLiteral(inputType)
      : "";
    if (tag === "input" && inputType === "text") {
      inputTypePredicate = "(not(@type) or " + inputTypePredicate + ")";
    }
    var target = "//" + tag + "[" +
      (tag === "input"
        ? inputTypePredicate + " and (" + targetPredicate + ")"
        : targetPredicate) + "]";
    var ancestor = element.parentElement;
    var depth = 0;

    while (
      ancestor &&
      ancestor !== document.documentElement &&
      depth < 12
    ) {
      var tagName = ancestor.tagName.toLowerCase();
      var ancestorCandidates = [];
      if (ancestor.id && !isDynamicId(ancestor.id)) {
        ancestorCandidates.push(
          "//*[@id=" + escapeXPathLiteral(ancestor.id) + "]"
        );
      }
      ["data-testid", "data-test", "data-cy"].forEach(function (attribute) {
        var value = normalizedText(ancestor.getAttribute(attribute));
        if (value && !isDynamicId(value)) {
          ancestorCandidates.push(
            "//*[@" + attribute + "=" + escapeXPathLiteral(value) + "]"
          );
        }
      });
      Array.prototype.forEach.call(ancestor.classList || [], function (className) {
        if (isStableStructuralClass(className)) {
          ancestorCandidates.push(
            "//" + tagName +
            "[contains(concat(' ',normalize-space(@class),' ')," +
            escapeXPathLiteral(" " + className + " ") + ")]"
          );
        }
      });
      if (["header", "nav", "main", "aside", "footer"].indexOf(tagName) !== -1) {
        ancestorCandidates.push("//" + tagName);
      }
      if (tagName === "form") {
        ancestorCandidates.push("//form");
      }
      var role = normalizedText(ancestor.getAttribute("role")).toLowerCase();
      if (role) {
        ancestorCandidates.push(
          "//*[@role=" + escapeXPathLiteral(role) + "]"
        );
      }

      for (var index = 0; index < ancestorCandidates.length; index += 1) {
        var ancestorXPath = ancestorCandidates[index];
        if (evaluateCount(ancestorXPath) !== 1) {
          continue;
        }
        var scopedXPath = ancestorXPath + target;
        if (evaluateCount(scopedXPath) === 1) {
          return {
            type: "label",
            rule_tier: 6,
            stability_score: "MEDIUM",
            value: scopedXPath,
            match_count: 1
          };
        }
      }
      ancestor = ancestor.parentElement;
      depth += 1;
    }
    return null;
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
    var inputType = tag === "input"
      ? (element.getAttribute("type") || "text").toLowerCase()
      : "";
    var inputButton = tag === "input" &&
      ["button", "submit", "reset"].indexOf(inputType) !== -1;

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
      var roleNameValue = "//" + tag + "[@role=" +
        escapeXPathLiteral(role) + " and @aria-label=" +
        escapeXPathLiteral(accessibleName) + "]";
      if (inputButton) {
        var inputNameMatch = "@aria-label=" +
          escapeXPathLiteral(accessibleName) + " or @value=" +
          escapeXPathLiteral(accessibleName) + " or @title=" +
          escapeXPathLiteral(accessibleName);
        if (
          inputType === "submit" &&
          accessibleName === "Submit"
        ) {
          inputNameMatch +=
            " or (not(@aria-label) and not(@aria-labelledby) " +
            "and not(@value) and not(@title))";
        } else if (inputType === "reset" && accessibleName === "Reset") {
          inputNameMatch +=
            " or (not(@aria-label) and not(@aria-labelledby) " +
            "and not(@value) and not(@title))";
        }
        roleNameValue = "//input[translate(@type," +
          "'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz')=" +
          escapeXPathLiteral(inputType) + " and (" + inputNameMatch + ")]";
      }
      candidates.push({
        type: "role_accessible_name",
        rule_tier: 4,
        stability_score: "MEDIUM",
        value: roleNameValue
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
      var labelMatch = "normalize-space(.)=" +
        escapeXPathLiteral(accessibleName) + " or @aria-label=" +
        escapeXPathLiteral(accessibleName);
      if (tag === "input" || tag === "textarea") {
        labelMatch += " or @value=" + escapeXPathLiteral(accessibleName) +
          " or @title=" + escapeXPathLiteral(accessibleName);
      }
      candidates.push({
        type: "label",
        rule_tier: 6,
        stability_score: "MEDIUM",
        value: "//" + tag + "[" + labelMatch + "]"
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
      var matchCount = evaluateCount(candidate.value);
      if (matchCount === 1) {
        candidate.match_count = matchCount;
        return candidate;
      }
      if (candidate.rule_tier === 6 && matchCount > 1) {
        var scopedCandidate = scopedLabelLocator(element, accessibleName);
        if (scopedCandidate) {
          return scopedCandidate;
        }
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
    if (
      x < 0 ||
      y < 0 ||
      x >= window.innerWidth ||
      y >= window.innerHeight
    ) {
      return {
        obstructed: false,
        reason: "Element click point is outside viewport"
      };
    }
    var stack = document.elementsFromPoint(x, y);
    if (!stack || !stack.length) {
      return {
        obstructed: true,
        reason: "No element found at target click point"
      };
    }
    var top = stack[0];
    if (top === element || element.contains(top) || top.contains(element)) {
      return {
        obstructed: false,
        reason: ""
      };
    }
    var description = top.tagName.toLowerCase();
    if (top.id) {
      description += "#" + top.id;
    }
    if (top.classList && top.classList.length) {
      description += "." + Array.prototype.join.call(top.classList, ".");
    }
    return {
      obstructed: true,
      reason: "Obstructed by " + description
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
    var interactableCandidates = candidates.filter(function (element) {
      return isInteractable(element);
    });
    var activeModalRoots = getActiveModalRoots(interactableCandidates);
    var elements = [];
    var seenLocators = {};

    interactableCandidates.forEach(function (element) {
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
      var stateFlags = getStateFlags(element, activeModalRoots);
      elements.push({
        id: elements.length,
        tag: element.tagName.toLowerCase(),
        role: getRole(element),
        accessible_name: accessibleName,
        visible_label: getLabel(element),
        item_context: getItemContext(element, accessibleName),
        context_container: getContextContainer(element),
        landmark: getLandmark(element),
        href: element.tagName.toLowerCase() === "a"
          ? element.getAttribute("href")
          : null,
        "data-testid": element.getAttribute("data-testid"),
        "data-cy": element.getAttribute("data-cy"),
        id_attribute: element.id || null,
        name: element.getAttribute("name"),
        type: element.getAttribute("type"),
        placeholder: element.getAttribute("placeholder"),
        normalized_text: normalizedText(element.textContent),
        locator_type: "xpath",
        locator: locator.value,
        rule_tier: locator.rule_tier,
        match_count: locator.match_count,
        stability_score: locator.stability_score,
        visible: true,
        enabled: true,
        unobstructed: !obstruction.obstructed,
        obstruction_reason: obstruction.reason,
        checked: stateFlags.checked,
        selected: stateFlags.selected,
        expanded: stateFlags.expanded,
        in_modal: stateFlags.in_modal,
        required: stateFlags.required,
        disabled: stateFlags.disabled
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

  installNavigationProtection();
  installMutationObserver();
  return distill();
})();
