import 'package:material_ui/material_ui.dart';
import 'package:flutter/foundation.dart' show kIsWeb;
import 'package:provider/provider.dart';

import '../../l10n/l10n.dart';
import '../../state/app_state.dart';
import '../app.dart';
import '../theme.dart';
import '../widgets/common.dart';
import '../../core/account_sync.dart';

class ProfileScreen extends StatelessWidget {
  const ProfileScreen({super.key});

  @override
  Widget build(BuildContext context) {
    final s = context.watch<AppState>();
    final muted = onSurfaceMuted(context);
    final name = s.userName.isEmpty ? tr('prof.defaultName') : s.userName;
    final letter = name.characters.first.toUpperCase();

    return ListView(
      padding: EdgeInsets.fromLTRB(20, 16, 20, navBarClearance(context)),
      children: [
        Text(tr('prof.title'),
            style: const TextStyle(fontSize: 27, fontWeight: FontWeight.w800)),
        const SizedBox(height: 16),
        Card(
          child: Padding(
            padding: const EdgeInsets.all(22),
            child: Column(
              children: [
                Container(
                  width: 80,
                  height: 80,
                  decoration: const BoxDecoration(
                    shape: BoxShape.circle,
                    gradient: LinearGradient(
                      colors: [Color(0xFFA6C29C), Color(0xFF294B35)],
                      begin: Alignment.topLeft,
                      end: Alignment.bottomRight,
                    ),
                  ),
                  child: Center(
                    child: Text(letter,
                        style: const TextStyle(
                            color: Colors.white,
                            fontSize: 30,
                            fontWeight: FontWeight.w700)),
                  ),
                ),
                const SizedBox(height: 12),
                InkWell(
                  onTap: () => _editName(context, s),
                  borderRadius: BorderRadius.circular(12),
                  child: Padding(
                    padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4),
                    child: Row(
                      mainAxisSize: MainAxisSize.min,
                      children: [
                        Text(name,
                            style: const TextStyle(
                                fontSize: 18, fontWeight: FontWeight.w700)),
                        const SizedBox(width: 6),
                        Icon(Icons.edit_outlined, size: 15, color: muted),
                      ],
                    ),
                  ),
                ),
                Text(tr('prof.role'),
                    style: TextStyle(color: muted, fontSize: 13)),
                const SizedBox(height: 14),
                Row(
                  children: [
                    StatCard('${s.plants.length}', tr('prof.statPlants')),
                    const SizedBox(width: 12),
                    StatCard('${s.observations.length}', tr('prof.statScans')),
                    const SizedBox(width: 12),
                    StatCard('${s.healthyCount}', tr('prof.statHealthy'),
                        color: C.green),
                  ],
                ),
              ],
            ),
          ),
        ),
        const SizedBox(height: 16),
        Card(
          clipBehavior: Clip.antiAlias,
          child: Column(
            children: [
              ListTile(
                leading: Icon(s.signedIn ? Icons.verified_user_outlined : Icons.account_circle_outlined,
                    color: C.green),
                title: Text(tr('prof.account')),
                subtitle: Text(s.signedIn
                    ? (s.accountEmail ?? tr('prof.signedIn'))
                    : tr('prof.signedOut')),
              ),
              if (!s.accountConfigured)
                Padding(
                  padding: const EdgeInsets.fromLTRB(16, 0, 16, 14),
                  child: Text(tr('prof.firebaseSetup'),
                      style: TextStyle(color: muted, fontSize: 12, height: 1.35)),
                ),
              if (s.accountConfigured && !s.signedIn) ...[
                Padding(
                  padding: const EdgeInsets.fromLTRB(16, 0, 16, 8),
                  child: SizedBox(
                    width: double.infinity,
                    child: FilledButton.icon(
                      onPressed: () => _signIn(context, s, s.signInWithGoogle),
                      icon: const Icon(Icons.account_circle_outlined),
                      label: Text(tr('prof.googleSignIn')),
                    ),
                  ),
                ),
                Padding(
                  padding: const EdgeInsets.fromLTRB(16, 0, 16, 14),
                  child: SizedBox(
                    width: double.infinity,
                    child: OutlinedButton.icon(
                      onPressed: () => _signIn(context, s, s.signInWithApple),
                      icon: const Icon(Icons.phone_iphone),
                      label: Text(tr('prof.appleSignIn')),
                    ),
                  ),
                ),
              ],
              if (s.signedIn) ...[
                const Divider(height: 1),
                ListTile(
                  leading: s.syncing
                      ? const SizedBox(width: 22, height: 22,
                          child: CircularProgressIndicator(strokeWidth: 2))
                      : const Icon(Icons.sync),
                  title: Text(tr('prof.syncNow')),
                  subtitle: Text(_syncLabel(s),
                      style: TextStyle(color: muted, fontSize: 12)),
                  onTap: s.syncing ? null : () => _sync(context, s),
                ),
                const Divider(height: 1),
                ListTile(
                  leading: const Icon(Icons.logout),
                  title: Text(tr('prof.signOut')),
                  onTap: () => _runAccountAction(context, s.signOut),
                ),
              ],
            ],
          ),
        ),
        const SizedBox(height: 16),
        Card(
          clipBehavior: Clip.antiAlias,
          child: Column(
            children: [
              ListTile(
                leading: const Icon(Icons.edit_outlined),
                title: Text(tr('prof.nickname')),
                subtitle: Text(name),
                trailing: Icon(Icons.chevron_right, color: muted),
                onTap: () => _editName(context, s),
              ),
              const Divider(height: 1),
              SwitchListTile(
                title: Text(tr('prof.dark')),
                value: s.dark,
                activeThumbColor: C.green,
                onChanged: s.setDark,
              ),
              const Divider(height: 1),
              ListTile(
                title: Text(tr('prof.lang')),
                trailing: Row(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    Text(s.lang.label, style: TextStyle(color: muted)),
                    Icon(Icons.chevron_right, color: muted),
                  ],
                ),
                onTap: () => _chooseLang(context, s),
              ),
              const Divider(height: 1),
              ListTile(
                title: Text(tr('prof.privacy')),
                subtitle: Text(tr('prof.privacyToast'),
                    style: TextStyle(fontSize: 12, color: muted, height: 1.35)),
              ),
              const Divider(height: 1),
              ListTile(
                title: Text(tr('prof.about')),
                trailing: Text(kIsWeb ? 'FloraCare 1.0 · web' : 'FloraCare 1.0',
                    style: TextStyle(color: muted)),
              ),
            ],
          ),
        ),
      ],
    );
  }

  Future<void> _editName(BuildContext context, AppState s) async {
    final controller = TextEditingController(text: s.userName);
    final value = await showDialog<String>(
      context: context,
      builder: (_) => AlertDialog(
        title: Text(tr('prof.editName')),
        content: TextField(
          controller: controller,
          autofocus: true,
          maxLength: 40,
          decoration: InputDecoration(hintText: tr('prof.defaultName')),
        ),
        actions: [
          TextButton(
              onPressed: () => Navigator.pop(context),
              child: Text(tr('common.cancel'))),
          TextButton(
              onPressed: () => Navigator.pop(context, controller.text),
              child: Text(tr('prof.save'))),
        ],
      ),
    );
    controller.dispose();
    if (value != null) await s.setUserName(value);
  }

  String _syncLabel(AppState s) {
    if (s.syncing) return tr('prof.syncing');
    return switch (s.lastSync?.status) {
      SyncStatus.uploaded => tr('prof.syncUploaded'),
      SyncStatus.downloaded => tr('prof.syncDownloaded'),
      SyncStatus.current => tr('prof.syncCurrent'),
      SyncStatus.conflict => tr('prof.syncConflict'),
      SyncStatus.unavailable => tr('prof.syncUnavailable'),
      SyncStatus.signedOut || null => tr('prof.syncInfo'),
    };
  }

  Future<void> _signIn(
    BuildContext context,
    AppState s,
    Future<void> Function() signIn,
  ) async {
    try {
      await signIn();
      if (s.lastSync?.status == SyncStatus.conflict && context.mounted) {
        await _sync(context, s);
      }
    } catch (_) {
      if (context.mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(content: Text(tr('prof.signInFailed'))),
        );
      }
    }
  }

  Future<void> _runAccountAction(
      BuildContext context, Future<void> Function() action) async {
    try {
      await action();
    } catch (_) {
      if (context.mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(content: Text(tr('prof.signInFailed'))),
        );
      }
    }
  }

  Future<void> _sync(BuildContext context, AppState s) async {
    var result = await s.syncAccount();
    if (result.status == SyncStatus.conflict && context.mounted) {
      final choice = await showDialog<SyncChoice>(
        context: context,
        builder: (dialogContext) => AlertDialog(
          title: Text(tr('prof.syncConflictTitle')),
          content: Text(tr(result.canUseDevice
              ? 'prof.syncConflict'
              : 'prof.syncAccountChanged')),
          actions: [
            TextButton(
              onPressed: () => Navigator.pop(dialogContext, SyncChoice.useCloud),
              child: Text(tr('prof.syncUseCloud')),
            ),
            if (result.canUseDevice)
              TextButton(
                onPressed: () => Navigator.pop(dialogContext, SyncChoice.useDevice),
                child: Text(tr('prof.syncUseDevice')),
              ),
          ],
        ),
      );
      if (choice != null) result = await s.syncAccount(choice: choice);
    }
    if (!context.mounted) return;
    final key = switch (result.status) {
      SyncStatus.uploaded => 'prof.syncUploaded',
      SyncStatus.downloaded => 'prof.syncDownloaded',
      SyncStatus.current => 'prof.syncCurrent',
      SyncStatus.conflict => 'prof.syncConflict',
      SyncStatus.unavailable => 'prof.syncUnavailable',
      SyncStatus.signedOut => 'prof.signedOut',
    };
    ScaffoldMessenger.of(context).showSnackBar(
      SnackBar(content: Text(tr(key))),
    );
  }

  Future<void> _chooseLang(BuildContext context, AppState s) async {
    final picked = await showDialog<Lang>(
      context: context,
      builder: (_) => SimpleDialog(
        title: Text(tr('prof.chooseLang')),
        children: Lang.values
            .map((l) => SimpleDialogOption(
                  onPressed: () => Navigator.pop(context, l),
                  child: Row(
                    children: [
                      Icon(
                          l == s.lang
                              ? Icons.radio_button_checked
                              : Icons.radio_button_unchecked,
                          size: 18,
                          color: l == s.lang ? C.green : onSurfaceMuted(context)),
                      const SizedBox(width: 10),
                      Text(l.label),
                    ],
                  ),
                ))
            .toList(),
      ),
    );
    if (picked != null) await s.setLang(picked);
  }

}
