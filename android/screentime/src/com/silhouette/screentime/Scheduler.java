package com.silhouette.screentime;

import android.app.AlarmManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.os.Build;

import java.util.Calendar;

/**
 * 上传时段：每天 10:00–03:00（跨午夜），每小时整点一次。
 * 也就是小时 ∈ {10..23, 0, 1, 2, 3}；其余时间（04:00–09:00）不闹。
 */
final class Scheduler {
    private static final int REQUEST_CODE = 1001;

    private Scheduler() {}

    static boolean isActiveHour(int hour) {
        return hour >= 10 || hour <= 3;
    }

    /** 严格晚于 now 的下一个整点，且落在上传时段里。 */
    static long nextSlot(long nowMs) {
        Calendar cal = Calendar.getInstance();
        cal.setTimeInMillis(nowMs);
        cal.set(Calendar.MINUTE, 0);
        cal.set(Calendar.SECOND, 0);
        cal.set(Calendar.MILLISECOND, 0);
        cal.add(Calendar.HOUR_OF_DAY, 1);
        for (int i = 0; i < 48; i++) {
            if (isActiveHour(cal.get(Calendar.HOUR_OF_DAY))) {
                return cal.getTimeInMillis();
            }
            cal.add(Calendar.HOUR_OF_DAY, 1);
        }
        return cal.getTimeInMillis();
    }

    static void scheduleNext(Context ctx) {
        Context app = ctx.getApplicationContext();
        long next = nextSlot(System.currentTimeMillis());
        AlarmManager am = (AlarmManager) app.getSystemService(Context.ALARM_SERVICE);
        if (am == null) return;

        Intent intent = new Intent(app, AlarmReceiver.class);
        intent.setAction("com.silhouette.screentime.UPLOAD");
        PendingIntent pi = PendingIntent.getBroadcast(
                app,
                REQUEST_CODE,
                intent,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);

        boolean exact = Build.VERSION.SDK_INT < 31 || am.canScheduleExactAlarms();
        if (exact) {
            am.setExactAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, next, pi);
        } else {
            // 没给「闹钟和提醒」权限时退回普通闹钟：可能晚几分钟，无所谓
            am.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, next, pi);
        }
        new Prefs(app).setNextAlarm(next);
    }

    static void cancel(Context ctx) {
        Context app = ctx.getApplicationContext();
        AlarmManager am = (AlarmManager) app.getSystemService(Context.ALARM_SERVICE);
        if (am == null) return;
        Intent intent = new Intent(app, AlarmReceiver.class);
        intent.setAction("com.silhouette.screentime.UPLOAD");
        PendingIntent pi = PendingIntent.getBroadcast(
                app,
                REQUEST_CODE,
                intent,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        am.cancel(pi);
        new Prefs(app).setNextAlarm(0L);
    }
}
