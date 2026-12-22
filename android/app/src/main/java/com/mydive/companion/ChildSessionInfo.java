package com.mydive.companion;

import android.graphics.Color;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.List;

/** Parsed active child-session summary sent in the companion snapshot/events. */
public final class ChildSessionInfo {
    public final String id;
    public final String name;
    public final String role;
    public final String state;
    public final String activityLabel;
    public final String activityColor;
    public final int contextPercent;

    private ChildSessionInfo(
            String id,
            String name,
            String role,
            String state,
            String activityLabel,
            String activityColor,
            int contextPercent) {
        this.id = id;
        this.name = name;
        this.role = role;
        this.state = state;
        this.activityLabel = activityLabel;
        this.activityColor = activityColor;
        this.contextPercent = contextPercent;
    }

    public static List<ChildSessionInfo> parseList(JSONArray array) {
        List<ChildSessionInfo> result = new ArrayList<>();
        if (array == null) {
            return result;
        }
        for (int i = 0; i < array.length(); i++) {
            JSONObject item = array.optJSONObject(i);
            if (item == null) {
                continue;
            }
            String id = item.optString("session_id", item.optString("id", ""));
            String name = item.optString("name", id);
            if (name.trim().isEmpty()) {
                name = id;
            }
            String role = item.optString("role", "");
            String state = item.optString("state", "running");
            JSONObject activity = item.optJSONObject("activity");
            String activityLabel = activity == null ? "" : activity.optString("label", "");
            String activityColor = activity == null ? "" : activity.optString("color", "");
            if (activityLabel.trim().isEmpty()) {
                String tool = item.optString("current_tool", "");
                activityLabel = !tool.trim().isEmpty() ? tool : item.optString("phase", "");
            }
            int contextPercent = -1;
            if (item.has("context_percent") && !item.isNull("context_percent")) {
                try {
                    contextPercent = Math.max(0, Math.min(100,
                            (int) Math.round(item.optDouble("context_percent", 0.0))));
                } catch (Exception ignored) {
                    contextPercent = -1;
                }
            }
            result.add(new ChildSessionInfo(
                    id, name, role, state, activityLabel, activityColor, contextPercent));
        }
        return result;
    }

    public int colorInt(int fallback) {
        try {
            return Color.parseColor(activityColor);
        } catch (Exception ignored) {
            return fallback;
        }
    }
}
