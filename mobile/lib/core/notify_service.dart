// v1.4.0 本地通知：预警系统通知（提示音可开关），前台/后台 isolate 均可调用。
import 'package:flutter_local_notifications/flutter_local_notifications.dart';

import 'warning_engine.dart';

class NotifyService {
  static final FlutterLocalNotificationsPlugin _plugin =
      FlutterLocalNotificationsPlugin();

  // v1.5.2：再换渠道 ID——v1.5.1 的 wav 被 release 资源收缩器误删，
  // 旧渠道已创建为无声且不可改，必须用全新渠道 ID 才能带上声音
  static const _channelSound = 'gz_warn_sound3';
  static const _channelMute = 'gz_warn_mute3';
  static int _lastNotifId = 0;

  static Future<void> init() async {
    const settings = InitializationSettings(
      android: AndroidInitializationSettings('@mipmap/ic_launcher'),
    );
    await _plugin.initialize(settings: settings);
    try {
      final android = _plugin.resolvePlatformSpecificImplementation<
          AndroidFlutterLocalNotificationsPlugin>();
      final channels = await android?.getNotificationChannels() ?? const [];
      for (final c in channels) {
        if (c.id == _channelSound) {
          // v1.6.1 渠道自愈：声音渠道若丢失自定义 wav 配置（被 ROM 改写或
          // 旧版本固化），删除后由下一次 showWarnings 自动带声音重建
          final s = c.sound;
          final ok = s is RawResourceAndroidNotificationSound &&
              s.sound == 'warn_sound';
          if (!ok) {
            await android?.deleteNotificationChannel(channelId: c.id);
          }
        } else if (c.id.startsWith('gz_warn') &&
            c.id != _channelMute &&
            c.id != 'gz_warn_default') {
          // 清理历史遗留渠道（v1.4.0/v1.5.1 的无声旧渠道）
          await android?.deleteNotificationChannel(channelId: c.id);
        }
      }
    } catch (_) {}
  }

  /// v1.6.1：通知环境诊断（权限 + 渠道状态），供设置页声音自检展示。
  static Future<Map<String, String>> diagnose() async {
    final r = <String, String>{};
    try {
      final android = _plugin.resolvePlatformSpecificImplementation<
          AndroidFlutterLocalNotificationsPlugin>();
      final enabled = await android?.areNotificationsEnabled();
      r['权限'] = enabled == true ? '已授予' : '被拒绝（通知根本不会弹出）';
      final channels = await android?.getNotificationChannels() ?? const [];
      if (channels.isEmpty) {
        r['渠道'] = '尚未创建（发过通知后才有）';
      }
      for (final c in channels) {
        final s = c.sound;
        final soundDesc = s == null
            ? '系统默认'
            : s is RawResourceAndroidNotificationSound
                ? 'raw/${s.sound}'
                : s.runtimeType.toString();
        r['渠道 ${c.id}'] =
            '重要性 ${c.importance.name} · 声音 $soundDesc';
      }
    } catch (e) {
      r['诊断异常'] = '$e';
    }
    return r;
  }

  /// v1.6.1：发一条使用「系统默认通知音」的对照测试通知。
  /// 与自带 wav 渠道配合定位：系统默认音响而 wav 不响=渠道/wav 问题；
  /// 两个都不响=手机侧（通知音量/勿扰）问题。
  static Future<void> showSystemDefaultSoundTest() async {
    await init();
    const details = NotificationDetails(
      android: AndroidNotificationDetails(
        'gz_warn_default',
        '声音诊断（系统默认音）',
        channelDescription: '对照测试：使用系统默认通知音',
        importance: Importance.max,
        priority: Priority.high,
        playSound: true,
        enableVibration: true,
        // 不指定 sound → 走系统默认通知音
        onlyAlertOnce: false,
      ),
    );
    const id = 9000;
    await _plugin.show(
        id: id,
        title: '声音诊断 · 系统默认音',
        body: '如果刚才听到系统提示音，说明手机音频正常',
        notificationDetails: details);
  }

  /// Android 13+ 运行时通知权限
  static Future<void> requestPermission() async {
    await _plugin
        .resolvePlatformSpecificImplementation<
            AndroidFlutterLocalNotificationsPlugin>()
        ?.requestNotificationsPermission();
  }

  /// 弹预警汇总通知（多条合并一条，Inbox 展开）。
  /// sound=true 走有声渠道（系统默认提示音+震动），false 走静默渠道。
  static Future<void> showWarnings(
      List<WarningItem> items, {required bool sound}) async {
    if (items.isEmpty) return;
    await init(); // 后台 isolate 每次独立初始化，前台重复初始化无副作用
    final first = items.first;
    final title = items.length == 1
        ? '${first.param}${first.type.label}预警'
        : '新增 ${items.length} 条安环预警';
    final body = '${first.entName} ${first.subname} '
        '${first.param} ${first.value}';
    final lines = items
        .take(6)
        .map((w) => '${w.subname} ${w.param} ${w.type.label} ${w.value}')
        .toList();
    final details = NotificationDetails(
      android: AndroidNotificationDetails(
        sound ? _channelSound : _channelMute,
        sound ? '安环预警（有声）' : '安环预警（静默）',
        channelDescription: '排口超标/同值/急剧变化预警',
        importance: Importance.max,
        priority: Priority.high,
        playSound: sound,
        enableVibration: sound,
        // v1.5.1：用随包 wav，避免部分机型系统默认提示音不响
        sound: sound ? const RawResourceAndroidNotificationSound('warn_sound') : null,
        onlyAlertOnce: false,
        styleInformation: InboxStyleInformation(lines),
      ),
    );
    // v1.5.1：固定 id 的通知更新默认不重播提示音；先撤旧通知再用新 id 弹，
    // 这样每条新预警都会真正响一次（通知栏仍只保留一条）。
    if (_lastNotifId != 0) {
      await _plugin.cancel(id: _lastNotifId);
    }
    final notifId = 9001 + (DateTime.now().millisecondsSinceEpoch % 100000);
    _lastNotifId = notifId;
    await _plugin.show(
        id: notifId, title: title, body: body, notificationDetails: details);
  }

  /// v1.6.0：按事件弹通知（升级有声渠道，恢复走静默渠道）。
  /// 空事件不弹——同等级持续/降级/远离限值的静默预警不打扰。
  static Future<void> showEvents(List<WarningEvent> events,
      {required bool sound}) async {
    final rising = events.where((e) => !e.recovered).toList();
    final recovered = events.where((e) => e.recovered).toList();
    if (rising.isNotEmpty) {
      await showWarnings(rising.map((e) => e.item).toList(), sound: sound);
    }
    if (recovered.isNotEmpty) {
      // 恢复提醒：静默渠道，只展示不响铃
      await showWarnings(recovered.map((e) => e.item).toList(), sound: false);
    }
  }
}
