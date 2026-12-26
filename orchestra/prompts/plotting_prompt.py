INSTRUCTION = """Extract one chart strictly from the experiment log for the requested figure.
Return JSON {"caption":"...", "chart":{"kind":"bar","labels":["..."],
"series":[{"name":"...", "values":[1]}],"y_label":"..."}}. Use bar, line, scatter or radar.
Match each label to its source value. Return an empty object if the data is unavailable."""
