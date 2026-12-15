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

  function escapeCssAttr(value) {
    return String(value).replace(/\\/g, "\\\\").replace(/"/g, '\\"');
  }

  function escapeCssIdent(value) {
    if (window.CSS && typeof window.CSS.escape === "function") {
      return window.CSS.escape(String(value));
    }
    return String(value).replace(/([^A-Za-z0-9_-])/g, "\\$1");
  }

  function cssMatchCount(rootNode, selector) {
    try {
      return rootNode.querySelectorAll(selector).length;
    } catch (error) {
      return 0;
    }
  }

  function buildCssLocator(element, rootNode) {
    var scope = rootNode || document;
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
        value: '[data-testid="' + escapeCssAttr(testId) + '"]'
      });
    }
    if (cyId) {
      candidates.push({
        type: "data-cy",
        rule_tier: 2,
        stability_score: "HIGH",
        value: '[data-cy="' + escapeCssAttr(cyId) + '"]'
      });
    }
    if (id && !isDynamicId(id)) {
      candidates.push({
        type: "stable_id",
        rule_tier: 3,
        stability_score: "HIGH",
        value: "#" + escapeCssIdent(id)
      });
    }
    if (role && element.getAttribute("aria-label")) {
      candidates.push({
        type: "role_accessible_name",
        rule_tier: 4,
        stability_score: "MEDIUM",
        value: tag + '[role="' + escapeCssAttr(role) + '"][aria-label="' +
          escapeCssAttr(element.getAttribute("aria-label")) + '"]'
      });
    }
    if (name) {
      candidates.push({
        type: "name",
        rule_tier: 5,
        stability_score: "MEDIUM",
        value: tag + '[name="' + escapeCssAttr(name) + '"]'
      });
    }
    if (element.getAttribute("aria-label")) {
      candidates.push({
        type: "label",
        rule_tier: 6,
        stability_score: "MEDIUM",
        value: tag + '[aria-label="' + escapeCssAttr(element.getAttribute("aria-label")) + '"]'
      });
    }
    if (placeholder) {
      candidates.push({
        type: "placeholder",
        rule_tier: 7,
        stability_score: "LOW",
        value: tag + '[placeholder="' + escapeCssAttr(placeholder) + '"]'
      });
    }
    if (tag === "input" && element.getAttribute("value")) {
      candidates.push({
        type: "label",
        rule_tier: 6,
        stability_score: "MEDIUM",
        value: 'input[value="' + escapeCssAttr(element.getAttribute("value")) + '"]'
      });
    }

    for (var i = 0; i < candidates.length; i += 1) {
      var candidate = candidates[i];
      if (cssMatchCount(scope, candidate.value) === 1) {
        candidate.match_count = 1;
        return candidate;
      }
    }

    // Structural CSS path inside rootNode (never XPath) as bounded last resort for shadow/iframe hosts
    var parts = [];
    var current = element;
    while (current && current.nodeType === 1 && current !== scope && parts.length < 8) {
      var curTag = current.tagName.toLowerCase();
      if (current.id && !isDynamicId(current.id)) {
        parts.unshift("#" + escapeCssIdent(current.id));
        break;
      }
      var parent = current.parentElement;
      if (!parent) {
        parts.unshift(curTag);
        break;
      }
      var sameTagSiblings = Array.prototype.filter.call(parent.children, function (sib) {
        return sib.tagName === current.tagName;
      });
      if (sameTagSiblings.length > 1) {
        var idx = sameTagSiblings.indexOf(current) + 1;
        parts.unshift(curTag + ":nth-of-type(" + idx + ")");
      } else {
        parts.unshift(curTag);
      }
      current = parent;
    }
    var structural = parts.join(" > ");
    if (structural && cssMatchCount(scope, structural) === 1) {
      return {
        type: "css_structural",
        rule_tier: 8,
        stability_score: "LOW",
        value: structural,
        match_count: 1
      };
    }
    return null;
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
    var semanticRoles = [
      "button", "link", "tab", "checkbox", "option", "combobox",
      "listbox", "menuitem", "treeitem", "radio", "switch"
    ];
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

  function getAccessibilityDetails(element, rootNode) {
    var scope = rootNode || element.ownerDocument || document;
    var controlsId = normalizedText(element.getAttribute("aria-controls"));
    var activeId = normalizedText(element.getAttribute("aria-activedescendant"));
    var controlsNode = controlsId && typeof scope.getElementById === "function"
      ? scope.getElementById(controlsId)
      : (controlsId ? scope.querySelector("#" + escapeCssIdent(controlsId)) : null);
    var activeNode = activeId && typeof scope.getElementById === "function"
      ? scope.getElementById(activeId)
      : (activeId ? scope.querySelector("#" + escapeCssIdent(activeId)) : null);
    return {
      aria_expanded: element.getAttribute("aria-expanded"),
      aria_controls: controlsId || null,
      aria_controls_role: controlsNode ? getRole(controlsNode) : null,
      aria_activedescendant: activeId || null,
      aria_activedescendant_label: activeNode ? normalizedText(activeNode.textContent).slice(0, 120) : null,
      aria_haspopup: element.getAttribute("aria-haspopup")
    };
  }

  function detectVirtualizedContainers(rootNode) {
    var scope = rootNode || document;
    var containers = [];
    var seen = [];
    var candidates = Array.prototype.slice.call(
      scope.querySelectorAll("[role='grid'],[role='table'],[data-virtualized],.virtual-scroll")
    );
    candidates.forEach(function (container) {
      if (seen.indexOf(container) !== -1) {
        return;
      }
      seen.push(container);
      var rows = container.querySelectorAll("[role='row'],tr,[data-row-index]");
      var css = buildCssLocator(container, scope);
      var ariaRowCount = parseInt(container.getAttribute("aria-rowcount") || "0", 10) || 0;
      if (
        container.scrollHeight > container.clientHeight ||
        ariaRowCount > rows.length ||
        container.hasAttribute("data-virtualized")
      ) {
        containers.push({
          locator: css ? css.value : "",
          strategy: "css",
          rendered_row_count: rows.length,
          aria_rowcount: ariaRowCount,
          scrollable: container.scrollHeight > container.clientHeight
        });
      }
    });
    return containers;
  }

  function readVirtualizedRows(containerSelector, maxRows) {
    var limit = Math.max(1, Math.min(Number(maxRows) || 50, 200));
    var container = document.querySelector(containerSelector);
    var scopeLimitation =
      "Top-level document only; identical rows under DOM recycling and nested/in-frame/in-shadow scroll containers are unsupported or unreliable";
    if (!container) {
      return {
        found: false,
        rows: [],
        scroll_top: 0,
        scroll_height: 0,
        client_height: 0,
        identity_mode: "heuristic_text",
        identity_reliable: false,
        scope_limitation: scopeLimitation
      };
    }
    var rowNodes = Array.prototype.slice.call(
      container.querySelectorAll("[role='row'],tr,[data-row-index]")
    );
    var rows = [];
    var allStable = true;
    for (var i = 0; i < rowNodes.length && rows.length < limit; i += 1) {
      var row = rowNodes[i];
      var text = normalizedText(row.textContent).slice(0, 200);
      if (!text) {
        continue;
      }
      var stableId =
        row.getAttribute("aria-rowindex") ||
        row.getAttribute("data-row-index") ||
        row.getAttribute("data-row-id") ||
        row.getAttribute("data-key") ||
        null;
      if (!stableId) {
        allStable = false;
      }
      rows.push({
        stable_id: stableId,
        row_index: stableId,
        viewport_slot: String(i),
        text: text
      });
    }
    var identityReliable = rows.length > 0 && allStable;
    return {
      found: true,
      rows: rows,
      scroll_top: container.scrollTop,
      scroll_height: container.scrollHeight,
      client_height: container.clientHeight,
      identity_mode: identityReliable ? "stable_id" : "heuristic_text",
      identity_reliable: identityReliable,
      scope_limitation: scopeLimitation
    };
  }

  function collectVisualControls(rootNode, contextChain, visualControls, seenVisual) {
    if (!rootNode || typeof rootNode.querySelectorAll !== "function") {
      return;
    }
    var candidates = Array.prototype.slice.call(
      rootNode.querySelectorAll("canvas,input[type='image'],[role='img'][tabindex],img[onclick],svg[onclick]")
    );
    candidates.forEach(function (el) {
      if (hasHiddenOrInertAncestor(el)) {
        return;
      }
      var rect = el.getBoundingClientRect();
      if (rect.width <= 0 || rect.height <= 0) {
        return;
      }
      var tag = el.tagName.toLowerCase();
      var label = getLabel(el) || normalizedText(el.getAttribute("alt")) || normalizedText(el.getAttribute("title")) || "";
      var key = JSON.stringify(contextChain) + "::" + tag + "::" + label + "::" + Math.round(rect.left) + ":" + Math.round(rect.top);
      if (seenVisual[key]) {
        return;
      }
      seenVisual[key] = true;
      visualControls.push({
        tag: tag,
        role: getRole(el) || (tag === "canvas" ? "canvas" : "img"),
        label: label.slice(0, 160),
        rect: {
          x: rect.left,
          y: rect.top,
          width: rect.width,
          height: rect.height
        },
        context_chain: contextChain.slice()
      });
    });
  }

  function extractSensitiveRegions() {
    var vw = Number(window.innerWidth || 0);
    var vh = Number(window.innerHeight || 0);
    var rawDpr = window.devicePixelRatio;
    var dpr = typeof rawDpr === "number" && isFinite(rawDpr) && rawDpr > 0 ? rawDpr : 0;
    var regions = [];
    var sensitiveTargets = [];
    var overlayCandidates = [];
    var textCandidates = [];
    var uninspectableRegions = [];

    function clampViewportRect(rect) {
      if (!rect || vw <= 0 || vh <= 0) {
        return null;
      }
      var x1 = Math.max(0, Math.min(vw, Number(rect.left || 0)));
      var y1 = Math.max(0, Math.min(vh, Number(rect.top || 0)));
      var x2 = Math.max(0, Math.min(vw, Number(rect.right || 0)));
      var y2 = Math.max(0, Math.min(vh, Number(rect.bottom || 0)));
      var width = x2 - x1;
      var height = y2 - y1;
      if (width <= 0 || height <= 0) {
        return null;
      }
      return { x: x1, y: y1, width: width, height: height };
    }

    function pushRegion(el, category) {
      if (!el || hasHiddenOrInertAncestor(el)) {
        return;
      }
      var clamped = clampViewportRect(el.getBoundingClientRect());
      if (!clamped) {
        return;
      }
      regions.push({
        x: clamped.x,
        y: clamped.y,
        width: clamped.width,
        height: clamped.height,
        category: category
      });
      sensitiveTargets.push({ el: el, rect: clamped });
    }

    function parseCssAlpha(colorStr) {
      var raw = String(colorStr || "").trim().toLowerCase();
      if (!raw || raw === "transparent") {
        return 0;
      }
      var slashMatch = raw.match(/rgba?\([^/]+\/\s*([0-9.]+%?)\s*\)/);
      if (slashMatch) {
        var slashAlpha = slashMatch[1];
        if (slashAlpha.slice(-1) === "%") {
          return Math.max(0, Math.min(1, parseFloat(slashAlpha) / 100));
        }
        return Math.max(0, Math.min(1, parseFloat(slashAlpha)));
      }
      var rgbaMatch = raw.match(/^rgba\(\s*[^,]+,\s*[^,]+,\s*[^,]+,\s*([0-9.]+)\s*\)$/);
      if (rgbaMatch) {
        var a = parseFloat(rgbaMatch[1]);
        return isFinite(a) ? Math.max(0, Math.min(1, a)) : 0;
      }
      if (/^rgb\(/.test(raw) || raw.charAt(0) === "#") {
        return 1;
      }
      return 1;
    }

    function rectsOverlap(a, b) {
      return (
        a.x < b.x + b.width &&
        a.x + a.width > b.x &&
        a.y < b.y + b.height &&
        a.y + a.height > b.y
      );
    }

    var secretKeywordRe = /(password|passcode|secret|token|\bpin\b|\botp\b|api[_ -]?key|auth[_ -]?code)/i;
    var financialKeywordRe = /(card.?number|credit.?card|debit.?card|\bcvv\b|\bcvc\b|security.?code|expir|\biban\b|routing.?number|account.?number|billing)/i;
    var piiKeywordRe = /(e-?mail|phone|mobile|\bssn\b|social.?security|national.?id|passport|tax.?id|\bdob\b|birth|address|street|postal|\bzip\b)/i;
    var emailValueRe = /[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/;
    var ssnValueRe = /\b\d{3}-\d{2}-\d{4}\b/;
    var cardValueRe = /\b(?:\d[ -]*?){13,19}\b/;
    var phoneValueRe = /(?:\+\d{1,3}[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}/;

    function scanRoot(rootNode, depth) {
      if (!rootNode || depth > 6 || typeof rootNode.querySelectorAll !== "function") {
        return;
      }
      // 1. Notifications / toasts / banners
      Array.prototype.slice.call(
        rootNode.querySelectorAll(
          "[role='alert'],[role='status'],[aria-live='polite'],[aria-live='assertive']," +
          ".toast,.snackbar,.notification,.alert,[class*='toast' i],[class*='banner' i],[class*='notification' i],[class*='snackbar' i]"
        )
      ).forEach(function (el) {
        pushRegion(el, "notification");
      });

      // 2. Inputs, fields & semantic PII/financial/secret attributes
      Array.prototype.slice.call(
        rootNode.querySelectorAll("input,textarea,select,[contenteditable='true'],td,th,dd")
      ).forEach(function (el) {
        if (hasHiddenOrInertAncestor(el)) {
          return;
        }
        var tag = el.tagName ? el.tagName.toLowerCase() : "";
        var inputType = tag === "input" ? normalizedText(el.getAttribute("type") || "text").toLowerCase() : "";
        var auto = normalizedText(el.getAttribute("autocomplete")).toLowerCase();
        var hint = [
          el.getAttribute("name"),
          el.getAttribute("id"),
          el.getAttribute("placeholder"),
          el.getAttribute("aria-label"),
          getLabel(el)
        ].filter(Boolean).join(" ");

        if (
          inputType === "password" ||
          auto.indexOf("password") !== -1 ||
          auto === "one-time-code" ||
          secretKeywordRe.test(hint)
        ) {
          pushRegion(el, "password_secret");
        } else if (auto.indexOf("cc-") === 0 || financialKeywordRe.test(hint)) {
          pushRegion(el, "financial");
        } else if (
          inputType === "email" ||
          inputType === "tel" ||
          piiKeywordRe.test(hint) ||
          tag === "td"
        ) {
          var fieldText = tag === "td" ? normalizedText(el.textContent) : (
            normalizedText(el.value) + " " + normalizedText(el.textContent)
          );
          if (
            inputType === "email" ||
            inputType === "tel" ||
            piiKeywordRe.test(hint) ||
            emailValueRe.test(fieldText) ||
            ssnValueRe.test(fieldText) ||
            phoneValueRe.test(fieldText) ||
            cardValueRe.test(fieldText)
          ) {
            pushRegion(el, cardValueRe.test(fieldText) ? "financial" : "pii");
          }
        }

        // Capture non-password text/value candidates for local Python-side SecretRedactor matching
        if (inputType !== "password" && textCandidates.length < 400) {
          var rawCandidate = normalizedText(el.value || el.textContent).slice(0, 300);
          var clamped = clampViewportRect(el.getBoundingClientRect());
          if (rawCandidate && clamped) {
            textCandidates.push({ rect: clamped, text: rawCandidate });
          }
        }
      });

      // 3. Visible text pattern scan + nested frames/shadow roots + uninspectable surfaces
      Array.prototype.slice.call(rootNode.querySelectorAll("*")).forEach(function (node) {
        if (hasHiddenOrInertAncestor(node)) {
          return;
        }
        var tag = node.tagName ? node.tagName.toLowerCase() : "";
        if (
          node.children &&
          node.children.length === 0 &&
          tag !== "script" &&
          tag !== "style"
        ) {
          var txt = normalizedText(node.textContent);
          if (txt) {
            if (cardValueRe.test(txt)) {
              pushRegion(node, "financial");
            } else if (emailValueRe.test(txt) || ssnValueRe.test(txt) || phoneValueRe.test(txt)) {
              pushRegion(node, "pii");
            }
            if (textCandidates.length < 400) {
              var candRect = clampViewportRect(node.getBoundingClientRect());
              if (candRect) {
                textCandidates.push({ rect: candRect, text: txt.slice(0, 300) });
              }
            }
          }
        }

        if (node.shadowRoot) {
          scanRoot(node.shadowRoot, depth + 1);
        } else if (tag.indexOf("-") !== -1) {
          var hostRect = clampViewportRect(node.getBoundingClientRect());
          if (hostRect && node.children.length === 0 && !normalizedText(node.textContent)) {
            uninspectableRegions.push({
              kind: "closed_shadow_host",
              rect: hostRect
            });
          }
        }

        if (tag === "iframe" || tag === "frame") {
          var frameRect = clampViewportRect(node.getBoundingClientRect());
          var frameDoc = null;
          try {
            frameDoc = node.contentDocument || null;
          } catch (err) {
            frameDoc = null;
          }
          if (frameDoc && frameDoc.documentElement) {
            scanRoot(frameDoc, depth + 1);
          } else if (frameRect) {
            uninspectableRegions.push({
              kind: "cross_origin_iframe",
              rect: frameRect
            });
          }
        }

        if (
          depth === 0 &&
          tag &&
          ["html", "body", "head", "script", "style", "header", "nav", "main", "footer"].indexOf(tag) === -1
        ) {
          overlayCandidates.push(node);
        }
      });
    }

    scanRoot(document, 0);

    overlayCandidates.forEach(function (node) {
      var tag = node.tagName ? node.tagName.toLowerCase() : "";
      if (
        typeof node.matches === "function" &&
        node.matches(
          "[role='dialog'],[aria-modal='true'],dialog[open]," +
          "[role='alert'],[role='status'],[aria-live='polite'],[aria-live='assertive']," +
          ".toast,.snackbar,.notification,.alert,[class*='toast' i],[class*='banner' i],[class*='notification' i],[class*='snackbar' i]"
        )
      ) {
        return;
      }
      var style = window.getComputedStyle(node);
      var position = String(style.position || "").toLowerCase();
      if (position !== "fixed" && position !== "sticky" && position !== "absolute") {
        return;
      }
      var zIndex = parseInt(style.zIndex, 10);
      if (!isFinite(zIndex) || zIndex < 100) {
        return;
      }
      var opacity = parseFloat(style.opacity || "1");
      if (!isFinite(opacity) || opacity < 0.8) {
        return;
      }
      var overlayRect = clampViewportRect(node.getBoundingClientRect());
      if (!overlayRect || overlayRect.width < 60 || overlayRect.height < 60) {
        return;
      }
      var bgAlpha = parseCssAlpha(style.backgroundColor);
      var hasBgImage = Boolean(style.backgroundImage && style.backgroundImage !== "none");
      var isPluginOrMedia = tag === "object" || tag === "embed" || tag === "video";
      var isCanvas = tag === "canvas";
      if (bgAlpha < 0.8 && !hasBgImage && !isPluginOrMedia && !isCanvas) {
        return;
      }
      var occludesSensitive = sensitiveTargets.some(function (target) {
        return (
          rectsOverlap(overlayRect, target.rect) &&
          !node.contains(target.el) &&
          !target.el.contains(node)
        );
      });
      if (isCanvas) {
        if (occludesSensitive) {
          uninspectableRegions.push({
            kind: "opaque_overlay",
            reason: "opaque_overlay",
            rect: overlayRect
          });
        }
        return;
      }
      var isEmptyFloatingLayer = node.children.length === 0 && !normalizedText(node.textContent);
      if (isPluginOrMedia || isEmptyFloatingLayer || occludesSensitive) {
        uninspectableRegions.push({
          kind: "opaque_overlay",
          reason: "opaque_overlay",
          rect: overlayRect
        });
      }
    });
    return {
      viewport: {
        width: vw,
        height: vh,
        dpr: dpr,
        scroll_x: Number(window.scrollX || 0),
        scroll_y: Number(window.scrollY || 0)
      },
      regions: regions,
      text_candidates: textCandidates,
      uninspectable_regions: uninspectableRegions
    };
  }

  function distill() {
    var elements = [];
    var seenKeys = {};
    var closedShadowHosts = [];
    var crossOriginIframes = [];
    var virtualizedContainers = detectVirtualizedContainers(document);
    var visualControls = [];
    var seenVisual = {};

    function evaluateInDoc(doc, xpath) {
      try {
        var res = doc.evaluate(
          xpath,
          doc,
          null,
          XPathResult.ORDERED_NODE_SNAPSHOT_TYPE,
          null
        );
        return res.snapshotLength;
      } catch (err) {
        return 0;
      }
    }

    function buildDocXPath(doc, element) {
      var original = buildLocator(element);
      if (original && evaluateInDoc(doc, original.value) === 1) {
        return original;
      }
      return null;
    }

    function collectFromRoot(rootNode, contextChain, ownerDoc) {
      var inShadow = contextChain.some(function (hop) { return hop.type === "shadow"; });
      var inIframe = contextChain.some(function (hop) { return hop.type === "iframe"; });
      var candidates = Array.prototype.slice.call(
        rootNode.querySelectorAll(
          "a,button,input,select,textarea,[role='button'],[role='link'],[role='tab']," +
          "[role='checkbox'],[role='option'],[role='combobox'],[role='listbox']," +
          "[role='menuitem'],[role='treeitem'],[role='radio'],[role='switch'],[contenteditable='true']"
        )
      );
      var interactableCandidates = candidates.filter(function (element) {
        return isInteractable(element);
      });
      var activeModalRoots = [];
      if (typeof rootNode.querySelectorAll === "function") {
        var modalNodes = Array.prototype.slice.call(
          rootNode.querySelectorAll("[role='dialog'],[aria-modal='true'],dialog[open]")
        );
        activeModalRoots = modalNodes.filter(function (modal) {
          if (!isVisibleModalContainer(modal)) {
            return false;
          }
          return interactableCandidates.some(function (el) {
            return modal.contains(el);
          });
        });
      }

      interactableCandidates.forEach(function (element) {
        var rect = element.getBoundingClientRect();
        var obstruction = getObstruction(element, rect);
        var locator = null;
        var locatorType = "xpath";
        if (inShadow) {
          // Strict W3C Shadow DOM rule: CSS-only inside shadow roots, never XPath
          locator = buildCssLocator(element, rootNode);
          locatorType = "css";
        } else if (inIframe) {
          locator = buildDocXPath(ownerDoc, element) || buildCssLocator(element, rootNode);
          locatorType = locator && locator.type === "css_structural" || (locator && locator.value.charAt(0) !== "/")
            ? "css"
            : "xpath";
        } else {
          locator = buildLocator(element);
          locatorType = "xpath";
        }
        if (!locator) {
          return;
        }
        var chainKey = JSON.stringify(contextChain) + "::" + locatorType + "::" + locator.value;
        if (seenKeys[chainKey]) {
          return;
        }
        seenKeys[chainKey] = true;
        var accessibleName = getLabel(element);
        var stateFlags = getStateFlags(element, activeModalRoots);
        var a11y = getAccessibilityDetails(element, rootNode);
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
          locator_type: locatorType,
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
          disabled: stateFlags.disabled,
          in_shadow: inShadow,
          in_iframe: inIframe,
          context_chain: contextChain.slice(),
          aria_expanded: a11y.aria_expanded,
          aria_controls: a11y.aria_controls,
          aria_controls_role: a11y.aria_controls_role,
          aria_activedescendant: a11y.aria_activedescendant,
          aria_activedescendant_label: a11y.aria_activedescendant_label,
          aria_haspopup: a11y.aria_haspopup
        });
      });

      collectVisualControls(rootNode, contextChain, visualControls, seenVisual);

      // Traverse nested open Shadow Roots and same-origin iframes (depth cap 6)
      if (contextChain.length >= 6) {
        return;
      }
      var allNodes = Array.prototype.slice.call(rootNode.querySelectorAll("*"));
      allNodes.forEach(function (node) {
        if (node.shadowRoot) {
          var hostCss = buildCssLocator(node, rootNode);
          if (hostCss && !hasHiddenOrInertAncestor(node)) {
            collectFromRoot(
              node.shadowRoot,
              contextChain.concat([{
                type: "shadow",
                locator: hostCss.value,
                strategy: "css"
              }]),
              ownerDoc
            );
          }
        } else if (
          node.tagName &&
          node.tagName.indexOf("-") !== -1 &&
          !hasHiddenOrInertAncestor(node)
        ) {
          var hostRect = node.getBoundingClientRect();
          if (
            hostRect.width > 0 &&
            hostRect.height > 0 &&
            node.children.length === 0 &&
            !normalizedText(node.textContent)
          ) {
            var closedCss = buildCssLocator(node, rootNode);
            closedShadowHosts.push({
              tag: node.tagName.toLowerCase(),
              id_attribute: node.id || null,
              locator: closedCss ? closedCss.value : "",
              context_chain: contextChain.slice(),
              reason: "Closed or inaccessible shadowRoot detected; traversal unsupported"
            });
          }
        }

        var nodeTag = node.tagName ? node.tagName.toLowerCase() : "";
        if ((nodeTag === "iframe" || nodeTag === "frame") && !hasHiddenOrInertAncestor(node)) {
          var frameCss = buildCssLocator(node, rootNode);
          if (!frameCss) {
            return;
          }
          var frameHop = {
            type: "iframe",
            locator: frameCss.value,
            strategy: "css"
          };
          var childChain = contextChain.concat([frameHop]);
          var accessibleDoc = null;
          try {
            accessibleDoc = node.contentDocument || null;
          } catch (securityErr) {
            accessibleDoc = null;
          }
          if (accessibleDoc && accessibleDoc.documentElement) {
            collectFromRoot(accessibleDoc, childChain, accessibleDoc);
          } else {
            var frameSrc = normalizedText(node.getAttribute("src"));
            if (frameSrc && frameSrc.indexOf("javascript:") !== 0) {
              crossOriginIframes.push({
                locator: frameCss.value,
                strategy: "css",
                context_chain: childChain,
                inside_shadow: inShadow,
                accessible_via_dom: false
              });
            }
          }
        }
      });
    }

    collectFromRoot(document, [], document);

    window.__AI_QA_SNAPSHOT_VERSION__ = snapshotVersion + 1;
    window.__AI_QA_MUTATION_VERSION__ = mutationVersion;
    return {
      snapshot_id: "page_" + String(window.__AI_QA_SNAPSHOT_VERSION__).padStart(3, "0"),
      mutation_version: mutationVersion,
      elements: elements,
      closed_shadow_hosts: closedShadowHosts,
      cross_origin_iframes: crossOriginIframes,
      virtualized_containers: virtualizedContainers,
      visual_controls: visualControls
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
    readMutationSignal: readMutationSignal,
    readVirtualizedRows: readVirtualizedRows,
    extractSensitiveRegions: extractSensitiveRegions
  };

  installNavigationProtection();
  installMutationObserver();
  return distill();
})();
