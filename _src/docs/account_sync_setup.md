# Google / Apple кіруі және деректерді синхрондау

Қолданба Firebase Authentication арқылы Google аккаунты мен Apple ID-ге кіреді. Firebase Storage қолданылмайды: өсімдіктер, скан тарихы және түпнұсқа фотолар қолданбаның backend сервері арқылы Supabase-ке сақталады.

## 1. Firebase жобасын дайындау

1. Жоба иесі Firebase консолінде жоба құрып, Authentication ішінен **Google** және **Apple** кіру әдістерін қосады.
2. Android және iOS қосымшаларын `kz.qunar.qunar` ID-імен тіркейді. Екі Firebase тіркеуінде де осы мәнді дәл жазыңыз.
3. Flutter жобасының `_src` бумасында FlutterFire CLI орнатып, `flutterfire configure` іске қосады. CLI жасаған `google-services.json`, `GoogleService-Info.plist`, `firebase_options.dart` файлдарын және Gradle өзгерістерін жобада қалдырады. Содан кейін `flutter pub get` орындайды.
4. Google кіруі үшін Firebase Android қолданбасына Android signing key-дің SHA-1 fingerprint-ін қосады. iOS-та `GoogleService-Info.plist` ішіндегі `REVERSED_CLIENT_ID` мәнін Xcode Runner target-інің URL Types бөліміне енгізеді.
5. Apple кіруі үшін Firebase-тегі Apple провайдеріне Apple Developer аккаунтынан Service ID, Team ID, Key ID және private key енгізіледі. Firebase көрсеткен return URL Apple Developer баптауында тіркеледі. iOS-та Runner үшін Sign in with Apple capability қосулы болуы керек; жобада entitlement дайындалған.

Apple кіруін Android-та да қосу үшін Apple Service ID мен Firebase callback/return URL параметрлері қажет. Apple қызметін App Store-ға жариялауға дайындау ақылы Apple Developer мүшелігін талап етуі мүмкін; төлем баптауларын жоба иесі/қамқоршысы шешсін.

## 2. Supabase және сервер

1. Supabase жобасында осы бумамен бірге берілген `backend/account_sync_schema.sql` файлын SQL Editor-де іске қосыңыз.
2. Supabase Storage ішінен **account-photos** атты private bucket құрыңыз. Файлдарды қолданба тікелей емес, Firebase токенін тексерген backend арқылы жібереді.
3. Render backend-інің Environment бөлімінде мына мәндерді енгізіңіз:
   - `SUPABASE_URL` — Supabase Project URL;
   - `SUPABASE_KEY` — тек сервердегі `service_role` кілті;
   - `FIREBASE_WEB_API_KEY` — Firebase Project settings ішіндегі Web API key.
4. Backend-ті қайта deploy етіңіз. Render-де Supabase қосылмаса, SQLite режимі тек уақытша әзірлеуге арналған және қайта deploy кезінде сақталмауы мүмкін.

## 3. Қосымшаны іске қосу

Flutter жоба түбірінен Google/Firebase файлдары жасалған соң:

```powershell
flutter pub get
flutter run --dart-define=AI_BACKEND_URL=https://floracare-backend-ynkm.onrender.com
```

`AI_BACKEND_URL` қолданбадағы талдау мен аккаунт синхрондау серверін көрсетеді. Жобаның GitHub Actions құрастыруы да осы мәнді өз build параметрлерінде беруі керек.

Алғаш кіргенде серверде дерек болмаса, телефондағы өсімдіктер мен скан тарихы жүктеледі. Басқа құрылғы сол Google/Apple аккаунтына кіргенде бұл деректер мен түпнұсқа фотоларды жүктейді. Екі жақта бір-бірінен бөлек өзгерістер болса, Профильдегі синхрондау қай нұсқаны сақтау керегін сұрайды; таңдаған көшірме екіншісін алмастырады.

Firebase немесе backend баптауы жасалмаса, қолданба жергілікті режимде жұмыс істей береді; кіру және бұлтқа синхрондау қосылмайды.
