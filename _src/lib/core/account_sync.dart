import 'dart:convert';
import 'dart:typed_data';

import 'package:crypto/crypto.dart';
import 'package:http/http.dart' as http;
import 'package:shared_preferences/shared_preferences.dart';

import 'account_service.dart';
import 'ai_service.dart';
import 'models.dart';
import 'photo_store.dart';
import 'repo.dart';

enum SyncChoice { useCloud, useDevice }

enum SyncStatus { uploaded, downloaded, current, conflict, unavailable, signedOut }

class _SyncConflict implements Exception {
  const _SyncConflict();
}

class SyncResult {
  const SyncResult(this.status, {this.canUseDevice = true, this.nickname = ''});

  final SyncStatus status;
  final bool canUseDevice;
  final String nickname;
}

/// Бір Firebase аккаунтына өсімдіктер, скан тарихы және түпнұсқа фотоларды
/// синхрондайды. Фото файлдары жеке сұраулармен жіберіледі, сондықтан
/// үлкен файлдар тарих JSON-ын үлкейтпейді.
class AccountSyncService {
  AccountSyncService(this.repo, this.account);

  final PlantRepo repo;
  final AccountService account;
  static const _ownerKey = 'cloud_sync_owner_uid';
  static const _dirtyKey = 'cloud_sync_dirty';
  static const _dataDirtyKey = 'cloud_sync_data_dirty';

  bool get backendConfigured => AiService.backendUrl.trim().isNotEmpty;

  Uri _uri(String path) => Uri.parse(
        '${AiService.backendUrl.replaceAll(RegExp(r'/+$'), '')}$path',
      );

  Future<Map<String, String>> _headers({String? contentType}) async => {
        'Authorization': 'Bearer ${await account.idToken()}',
        if (contentType != null) 'Content-Type': contentType,
      };

  Future<SyncResult> sync({SyncChoice? choice, required String nickname}) async {
    final user = account.user;
    if (user == null) return const SyncResult(SyncStatus.signedOut);
    if (!backendConfigured) return const SyncResult(SyncStatus.unavailable);

    final prefs = await SharedPreferences.getInstance();
    try {
      final remoteResponse = await http
          .get(_uri('/api/account/state'), headers: await _headers())
          .timeout(const Duration(seconds: 30));
      if (remoteResponse.statusCode != 200) {
        return const SyncResult(SyncStatus.unavailable);
      }
      final response = jsonDecode(utf8.decode(remoteResponse.bodyBytes))
          as Map<String, dynamic>;
      final remote = response['state'] as Map<String, dynamic>?;
      final remoteVersion = response['updated_at'] as String? ?? '';

      final plants = await repo.listPlants();
      final observations = await repo.listObservations();
      final localHasData = plants.isNotEmpty || observations.isNotEmpty;
      final localOwner = prefs.getString(_ownerKey);
      final ownerMismatch = localOwner != null &&
          localOwner.isNotEmpty &&
          localOwner != user.uid;
      final firstLinkWithLocalData = localOwner == null && localHasData;
      final dirty = prefs.getBool(_dirtyKey) ?? false;
      final dataDirty = prefs.getBool(_dataDirtyKey) ?? false;
      final lastVersion = prefs.getString('cloud_sync_version_${user.uid}') ?? '';

      final conflict = ownerMismatch ||
          (remote != null && firstLinkWithLocalData) ||
          (remote != null && dirty && dataDirty && remoteVersion != lastVersion);
      if (conflict && choice == null) {
        return SyncResult(SyncStatus.conflict, canUseDevice: !ownerMismatch);
      }
      if (ownerMismatch && choice == SyncChoice.useDevice) {
        return const SyncResult(SyncStatus.conflict, canUseDevice: false);
      }

      // A nickname-only edit can be carried over newer cloud data safely.
      if (choice == null &&
          remote != null &&
          dirty &&
          !dataDirty &&
          remoteVersion != lastVersion) {
        await _download(remote);
        final state = await _localSnapshot(
          await repo.listPlants(),
          await repo.listObservations(),
          remote,
          nickname,
        );
        final saveResponse = await http
            .put(_uri('/api/account/state'),
                headers: await _headers(contentType: 'application/json'),
                body: jsonEncode({
                  'state': state,
                  'expected_updated_at': remoteVersion,
                }))
            .timeout(const Duration(seconds: 90));
        if (saveResponse.statusCode == 409) {
          return const SyncResult(SyncStatus.conflict);
        }
        if (saveResponse.statusCode != 200) {
          return const SyncResult(SyncStatus.unavailable);
        }
        final saved = jsonDecode(utf8.decode(saveResponse.bodyBytes))
            as Map<String, dynamic>;
        await prefs.setString(_ownerKey, user.uid);
        await prefs.setString('cloud_sync_version_${user.uid}',
            saved['updated_at'] as String? ?? '');
        await prefs.setBool(_dirtyKey, false);
        await prefs.setBool(_dataDirtyKey, false);
        return SyncResult(SyncStatus.uploaded, nickname: nickname);
      }

      final useCloud = choice == SyncChoice.useCloud ||
          (choice == null &&
              remote != null &&
              !dirty &&
              !ownerMismatch &&
              remoteVersion != lastVersion);
      if (useCloud) {
        final nickname = await _download(remote);
        await prefs.setString(_ownerKey, user.uid);
        await prefs.setString('cloud_sync_version_${user.uid}', remoteVersion);
        await prefs.setBool(_dirtyKey, false);
        await prefs.setBool(_dataDirtyKey, false);
        return SyncResult(SyncStatus.downloaded, nickname: nickname);
      }

      if (remote != null && !dirty && !ownerMismatch && choice == null) {
        return const SyncResult(SyncStatus.current);
      }

      final state = await _localSnapshot(
        plants,
        observations,
        choice == SyncChoice.useDevice ? null : remote,
        nickname,
      );
      final saveResponse = await http
          .put(_uri('/api/account/state'),
              headers: await _headers(contentType: 'application/json'),
              body: jsonEncode({
                'state': state,
                'expected_updated_at': remoteVersion,
              }))
          .timeout(const Duration(seconds: 90));
      if (saveResponse.statusCode == 409) {
        return const SyncResult(SyncStatus.conflict);
      }
      if (saveResponse.statusCode != 200) {
        return const SyncResult(SyncStatus.unavailable);
      }
      final saved = jsonDecode(utf8.decode(saveResponse.bodyBytes))
          as Map<String, dynamic>;
      await prefs.setString(_ownerKey, user.uid);
      await prefs.setString('cloud_sync_version_${user.uid}',
          saved['updated_at'] as String? ?? '');
      await prefs.setBool(_dirtyKey, false);
      await prefs.setBool(_dataDirtyKey, false);
      return SyncResult(SyncStatus.uploaded,
          nickname: state['nickname'] as String? ?? '');
    } on _SyncConflict {
      return const SyncResult(SyncStatus.conflict);
    } catch (_) {
      return const SyncResult(SyncStatus.unavailable);
    }
  }

  Future<Map<String, Object?>> _localSnapshot(
    List<Plant> plants,
    List<Observation> observations,
    Map<String, dynamic>? remote,
    String nickname,
  ) async {
    final remoteHashes = (remote?['photo_hashes'] as Map? ?? const {})
        .map((key, value) => MapEntry('$key', '$value'));
    final remoteMimes = (remote?['photo_mimes'] as Map? ?? const {})
        .map((key, value) => MapEntry('$key', '$value'));
    final photoHashes = <String, String>{};
    final photoMimes = <String, String>{};
    final photoBytes = <String, Uint8List>{};
    final observationMaps = <Map<String, Object?>>[];

    for (final observation in observations) {
      final row = observation.toMap();
      row.remove('photo_path');
      final id = '${observation.id}';
      final bytes = await readPhotoBytes(observation.photoPath);
      if (bytes != null && bytes.isNotEmpty) {
        final hash = sha256.convert(bytes).toString();
        row['has_original_photo'] = true;
        photoHashes[id] = hash;
        photoMimes[id] = _mimeForPath(observation.photoPath);
        if (remoteHashes[id] != hash) photoBytes[id] = bytes;
      } else if (remoteHashes.containsKey(id)) {
        row['has_original_photo'] = true;
        photoHashes[id] = remoteHashes[id]!;
        photoMimes[id] = remoteMimes[id] ?? 'image/jpeg';
      } else {
        row['has_original_photo'] = false;
      }
      observationMaps.add(row);
    }

    for (final entry in photoBytes.entries) {
      final response = await http
          .put(_uri('/api/account/photos/${entry.key}'),
              headers: await _headers(
                  contentType: photoMimes[entry.key] ?? 'image/jpeg'),
              body: entry.value)
          .timeout(const Duration(seconds: 90));
      if (response.statusCode == 409) throw const _SyncConflict();
      if (response.statusCode != 200) throw StateError('Фото жүктелмеді.');
    }

    return {
      'nickname': nickname,
      'plants': plants.map((plant) => plant.toMap()).toList(),
      'observations': observationMaps,
      'photo_hashes': photoHashes,
      'photo_mimes': photoMimes,
    };
  }

  String _mimeForPath(String path) {
    final value = path.toLowerCase();
    if (value.endsWith('.png')) return 'image/png';
    if (value.endsWith('.webp')) return 'image/webp';
    return 'image/jpeg';
  }

  Future<String> _download(Map<String, dynamic>? remote) async {
    final state = remote ?? const <String, dynamic>{};
    final plants = (state['plants'] as List? ?? const [])
        .map((row) => Map<String, Object?>.from(row as Map))
        .toList();
    final observations = (state['observations'] as List? ?? const [])
        .map((row) => Map<String, Object?>.from(row as Map))
        .toList();
    final photoHashes = (state['photo_hashes'] as Map? ?? const {})
        .map((key, value) => MapEntry('$key', '$value'));

    for (final row in observations) {
      final id = '${row['id']}';
      if (!photoHashes.containsKey(id)) {
        row['photo_path'] = '';
        continue;
      }
      final response = await http
          .get(_uri('/api/account/photos/$id'), headers: await _headers())
          .timeout(const Duration(seconds: 90));
      if (response.statusCode == 200 && response.bodyBytes.isNotEmpty) {
        final contentType = response.headers['content-type'] ?? '';
        final ext = contentType.contains('png')
            ? 'png'
            : contentType.contains('webp')
                ? 'webp'
                : 'jpg';
        row['photo_path'] = await savePhotoBytes(response.bodyBytes, ext);
      } else {
        row['photo_path'] = '';
      }
    }
    await repo.replaceSnapshot(plants: plants, observations: observations);
    return (state['nickname'] ?? '') as String;
  }
}
