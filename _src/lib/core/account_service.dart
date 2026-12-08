import 'package:firebase_auth/firebase_auth.dart';
import 'package:firebase_core/firebase_core.dart';
import 'package:flutter/foundation.dart';
import 'package:google_sign_in/google_sign_in.dart';

/// Google және Apple аккаунттарына арналған Firebase Authentication қабаты.
/// Firebase кілттері жобаға қосылмаса да қолданба іске қосыла береді.
class AccountService {
  AccountService();

  bool _googleInitialized = false;

  bool get configured => Firebase.apps.isNotEmpty;
  bool get supportedPlatform => !kIsWeb &&
      (defaultTargetPlatform == TargetPlatform.android ||
          defaultTargetPlatform == TargetPlatform.iOS);
  User? get user => configured ? FirebaseAuth.instance.currentUser : null;
  String? get email => user?.email;

  Future<UserCredential> signInWithGoogle() async {
    _ensureReady();
    if (!supportedPlatform) throw StateError('Бұл платформа қолдау таппайды.');
    if (!_googleInitialized) {
      await GoogleSignIn.instance.initialize();
      _googleInitialized = true;
    }
    final googleUser = await GoogleSignIn.instance.authenticate();
    final credential = GoogleAuthProvider.credential(
      idToken: googleUser.authentication.idToken,
    );
    return FirebaseAuth.instance.signInWithCredential(credential);
  }

  Future<UserCredential> signInWithApple() async {
    _ensureReady();
    if (!supportedPlatform) throw StateError('Бұл платформа қолдау таппайды.');
    final provider = AppleAuthProvider()
      ..addScope('email')
      ..addScope('name');
    return FirebaseAuth.instance.signInWithProvider(provider);
  }

  Future<void> signOut() async {
    if (!configured) return;
    await FirebaseAuth.instance.signOut();
    if (_googleInitialized) await GoogleSignIn.instance.signOut();
  }

  Future<void> updateNickname(String value) async {
    if (!configured) return;
    await FirebaseAuth.instance.currentUser?.updateDisplayName(value);
  }

  Future<String> idToken() async {
    _ensureReady();
    final current = FirebaseAuth.instance.currentUser;
    if (current == null) throw StateError('Аккаунтқа кіріңіз.');
    final token = await current.getIdToken(true);
    if (token == null || token.isEmpty) throw StateError('Аккаунт токені жоқ.');
    return token;
  }

  void _ensureReady() {
    if (!configured) throw StateError('Firebase әлі бапталмаған.');
  }
}
