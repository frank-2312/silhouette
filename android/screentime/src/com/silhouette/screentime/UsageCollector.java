package com.silhouette.screentime;

import android.app.AppOpsManager;
import android.app.usage.UsageEvents;
import android.app.usage.UsageStatsManager;
import android.content.Context;
import android.content.pm.ApplicationInfo;
import android.content.pm.PackageManager;
import android.os.Build;
import android.os.Process;

import org.json.JSONArray;
import org.json.JSONObject;

import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Calendar;
import java.util.Collections;
import java.util.Comparator;
import java.util.Date;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;

/**
 * 采集「今天 0 点到现在」的累计：每个 app 的前台时长 / 打开次数 / 中文名，
 * 解锁次数、首次和最后一次使用时刻。全部来自系统 UsageStatsManager。
 *
 * 时长和打开次数都从 queryEvents 事件流里逐段累加，不用
 * queryUsageStats / queryAndAggregateUsageStats：那两个接口把区间「扩展到
 * 最近的整周期」（按天/小时分桶），从 0 点查会把前一天的使用也带进来，
 * 实测抖音被多算成 3 倍。
 */
final class UsageCollector {
    private static final long LAUNCH_GAP_MS = 30_000L;

    private UsageCollector() {}

    static boolean hasPermission(Context ctx) {
        try {
            AppOpsManager ops = (AppOpsManager) ctx.getSystemService(Context.APP_OPS_SERVICE);
            if (ops == null) return false;
            int mode;
            if (Build.VERSION.SDK_INT >= 29) {
                mode = ops.unsafeCheckOpNoThrow(
                        AppOpsManager.OPSTR_GET_USAGE_STATS, Process.myUid(), ctx.getPackageName());
            } else {
                mode = ops.checkOpNoThrow(
                        AppOpsManager.OPSTR_GET_USAGE_STATS, Process.myUid(), ctx.getPackageName());
            }
            return mode == AppOpsManager.MODE_ALLOWED;
        } catch (Throwable t) {
            return false;
        }
    }

    static JSONObject collectToday(Context ctx) throws Exception {
        long now = System.currentTimeMillis();
        return collectRange(ctx, startOfToday(now), now);
    }

    /**
     * 昨天 0 点到今天 0 点。0 点以后触发时补传一次，把前一天 23:00–24:00
     * 缺的那一段补齐（服务端按天覆盖，重复发无副作用）。
     */
    static JSONObject collectYesterday(Context ctx) throws Exception {
        long todayStart = startOfToday(System.currentTimeMillis());
        Calendar cal = Calendar.getInstance();
        cal.setTimeInMillis(todayStart);
        cal.add(Calendar.DAY_OF_YEAR, -1);
        return collectRange(ctx, cal.getTimeInMillis(), todayStart);
    }

    private static long startOfToday(long now) {
        Calendar cal = Calendar.getInstance();
        cal.setTimeInMillis(now);
        cal.set(Calendar.HOUR_OF_DAY, 0);
        cal.set(Calendar.MINUTE, 0);
        cal.set(Calendar.SECOND, 0);
        cal.set(Calendar.MILLISECOND, 0);
        return cal.getTimeInMillis();
    }

    static JSONObject collectRange(Context ctx, long start, long end) throws Exception {
        UsageStatsManager usm =
                (UsageStatsManager) ctx.getSystemService(Context.USAGE_STATS_SERVICE);
        String day = new SimpleDateFormat("yyyy-MM-dd", Locale.US).format(new Date(start));

        JSONObject root = new JSONObject();
        root.put("v", 1);
        root.put("device", Build.MANUFACTURER + " " + Build.MODEL);
        root.put("day", day);

        Map<String, Long> durations = new HashMap<String, Long>();
        Map<String, Integer> launches = new HashMap<String, Integer>();
        int unlocks = 0;
        long firstUse = 0;
        long lastUse = 0;

        if (usm != null) {
            UsageEvents events = usm.queryEvents(start, end);
            if (events != null) {
                // 同时可能有多个 activity 处于 resumed（同一 app 的多个页面、小窗、
                // 悬浮界面），所以按 (pkg, class) 维护活跃集合、按时间段累计并集时长，
                // 不能只记「当前唯一前台」——那样会提前把还开着的 app 关掉。
                Map<String, HashSet<String>> active = new HashMap<String, HashSet<String>>();
                Map<String, Long> lastActiveEnd = new HashMap<String, Long>();
                UsageEvents.Event ev = new UsageEvents.Event();
                long lastTs = start;
                while (events.hasNextEvent()) {
                    events.getNextEvent(ev);
                    int type = ev.getEventType();
                    long ts = ev.getTimeStamp();
                    if (ts < start) ts = start;
                    if (ts > end) ts = end;
                    if (ts > lastTs) {
                        if (!active.isEmpty()) {
                            long delta = ts - lastTs;
                            for (String p : active.keySet()) addDuration(durations, p, delta);
                        }
                        lastTs = ts;
                    }
                    String pkg = ev.getPackageName();
                    String cls = ev.getClassName() == null ? "" : ev.getClassName();
                    if (type == UsageEvents.Event.ACTIVITY_RESUMED) {
                        if (pkg == null || pkg.isEmpty() || pkg.equals(ctx.getPackageName())) {
                            continue;
                        }
                        HashSet<String> set = active.get(pkg);
                        if (set == null) {
                            set = new HashSet<String>();
                            active.put(pkg, set);
                        }
                        boolean wasIdle = set.isEmpty();
                        set.add(cls);
                        if (wasIdle) {
                            // 30 秒内同 app 换页面/回桌面再回来不算新打开
                            Long ended = lastActiveEnd.get(pkg);
                            if (ended == null || ts - ended >= LAUNCH_GAP_MS) {
                                Integer old = launches.get(pkg);
                                launches.put(pkg, old == null ? 1 : old + 1);
                            }
                        }
                        if (firstUse == 0 || ts < firstUse) firstUse = ts;
                        if (ts > lastUse) lastUse = ts;
                    } else if (type == UsageEvents.Event.ACTIVITY_PAUSED
                            || type == UsageEvents.Event.ACTIVITY_STOPPED) {
                        if (pkg == null) continue;
                        HashSet<String> set = active.get(pkg);
                        if (set != null) {
                            set.remove(cls);
                            if (set.isEmpty()) {
                                active.remove(pkg);
                                lastActiveEnd.put(pkg, ts);
                            }
                        }
                    } else if (type == UsageEvents.Event.SCREEN_NON_INTERACTIVE
                            || type == UsageEvents.Event.KEYGUARD_SHOWN
                            || type == UsageEvents.Event.DEVICE_SHUTDOWN) {
                        // 锁屏/息屏/关机时不一定补发 PAUSED，这里兜底截断
                        if (!active.isEmpty()) {
                            for (String p : active.keySet()) lastActiveEnd.put(p, ts);
                            active.clear();
                        }
                    } else if (type == UsageEvents.Event.KEYGUARD_HIDDEN) {
                        unlocks++;
                    }
                }
                if (end > lastTs && !active.isEmpty()) {
                    long delta = end - lastTs;
                    for (String p : active.keySet()) addDuration(durations, p, delta);
                }
            }
        }

        PackageManager pm = ctx.getPackageManager();
        List<String> pkgs = new ArrayList<String>(durations.keySet());
        Collections.sort(pkgs, new Comparator<String>() {
            @Override
            public int compare(String a, String b) {
                return Long.compare(durations.get(b), durations.get(a));
            }
        });

        JSONArray apps = new JSONArray();
        for (String pkg : pkgs) {
            long ms = durations.get(pkg);
            if (ms <= 0) continue;
            String label = "";
            try {
                ApplicationInfo ai = pm.getApplicationInfo(pkg, 0);
                CharSequence cs = pm.getApplicationLabel(ai);
                if (cs != null) label = cs.toString();
            } catch (Throwable ignored) {
                label = "";
            }
            JSONObject a = new JSONObject();
            a.put("pkg", pkg);
            a.put("label", label);
            a.put("ms", ms);
            Integer count = launches.get(pkg);
            a.put("launches", count == null ? 0 : count);
            apps.put(a);
        }
        root.put("unlocks", unlocks);
        if (firstUse > 0) root.put("firstUseAt", firstUse);
        if (lastUse > 0) root.put("lastUseAt", lastUse);
        root.put("apps", apps);
        return root;
    }

    private static void addDuration(Map<String, Long> durations, String pkg, long ms) {
        if (ms <= 0) return;
        Long old = durations.get(pkg);
        durations.put(pkg, old == null ? ms : old + ms);
    }
}
