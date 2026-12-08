import 'package:material_ui/material_ui.dart';
import 'package:provider/provider.dart';
import 'package:firebase_core/firebase_core.dart';

import 'core/account_service.dart';
import 'core/account_sync.dart';
import 'core/repo_factory.dart';
import 'state/app_state.dart';
import 'ui/app.dart';

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  try {
    if (Firebase.apps.isEmpty) await Firebase.initializeApp();
  } catch (_) {
    // Firebase конфигурация жасалғанша қолданба жергілікті режимде ашылады.
  }
  final repo = createRepo();
  final account = AccountService();
  final state = AppState(repo, account, AccountSyncService(repo, account));
  await state.init();
  runApp(
    ChangeNotifierProvider<AppState>.value(
      value: state,
      child: const FloraCareApp(),
    ),
  );
}
