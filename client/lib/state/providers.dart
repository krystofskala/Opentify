import '../core/diagnostics.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import 'auth_controller.dart' show authProvider;

import '../core/api_client.dart';
import '../core/config.dart';
import '../core/realtime_event.dart';
import '../core/ws_client.dart';
import '../data/listens_repository.dart';
import '../data/catalog_repository.dart';
import '../models/playlist_model.dart';
import '../data/browse_repository.dart';
import '../data/home_repository.dart';
import '../data/library_repository.dart';
import '../data/lyrics_repository.dart';
import '../data/playlists_repository.dart';
import '../data/provisioning_repository.dart';
import '../data/recommendations_repository.dart';
import '../data/wrapped_repository.dart';
import 'audio_player_controller.dart';
import 'auth_controller.dart' show deviceName;
import 'liked_songs_controller.dart' show likedSongsControllerProvider;

/// Sdílený `ApiClient` -- jedna instance pro celou appku (connection reuse),
/// zavřená při dispose containeru (hot-restart v devu, ne v produkci).
final Provider<ApiClient> apiClientProvider = Provider<ApiClient>((ref) {
  final client = ApiClient(
    baseUrl: AppConfig.apiBaseUrl,
    deviceId: AppConfig.deviceId,
  );
  // 401 mimo přihlašování -> znovu `/auth/me` (AuthGate ukáže přihlášení).
  client.onUnauthorized = () => Future.microtask(() => ref.invalidate(authProvider));
  ref.onDispose(client.close);
  return client;
});

final catalogRepositoryProvider = Provider<CatalogRepository>((ref) {
  return CatalogRepository(ref.watch(apiClientProvider));
});

final recommendationsRepositoryProvider = Provider<RecommendationsRepository>((ref) {
  return RecommendationsRepository(ref.watch(apiClientProvider));
});

final provisioningRepositoryProvider = Provider<ProvisioningRepository>((ref) {
  return ProvisioningRepository(ref.watch(apiClientProvider));
});

final homeRepositoryProvider = Provider<HomeRepository>((ref) {
  return HomeRepository(ref.watch(apiClientProvider));
});

/// Celá obrazovka Domů jedním voláním (`GET /home`, snapshoty v DB).
final browseRepositoryProvider = Provider<BrowseRepository>((ref) => BrowseRepository(ref.watch(apiClientProvider)));

/// Kategorie stránky Procházet -- pevný seznam, stačí jednou za běh appky.
/// Krátký výpadek serveru (restart, probuzení telefonu) zkusí ještě dvakrát,
/// než ukáže chybu -- jinak by Procházet zůstalo prázdné až do zavření appky.
final browseCategoriesProvider = FutureProvider<List<BrowseCategory>>((ref) async {
  final repo = ref.watch(browseRepositoryProvider);
  for (var attempt = 0;; attempt++) {
    try {
      return await repo.categories();
    } catch (_) {
      if (attempt >= 2) rethrow;
      await Future<void>.delayed(Duration(seconds: 3 * (attempt + 1)));
    }
  }
});

final browsePageProvider = FutureProvider.autoDispose.family<BrowsePage, String>((ref, id) {
  return ref.watch(browseRepositoryProvider).page(id);
});

/// Sekce "Playlisty" v Hledat (Deezer, převezmou se až při otevření).
final searchPlaylistsProvider = FutureProvider.autoDispose.family<List<BrowsePlaylist>, String>((ref, query) {
  return ref.watch(browseRepositoryProvider).searchPlaylists(query);
});

final wrappedRepositoryProvider = Provider<WrappedRepository>((ref) => WrappedRepository(ref.watch(apiClientProvider)));

final wrappedIndexProvider = FutureProvider.autoDispose<WrappedIndex>((ref) {
  return ref.watch(wrappedRepositoryProvider).index();
});

final wrappedStatsProvider = FutureProvider.autoDispose.family<WrappedStats, String>((ref, period) {
  return ref.watch(wrappedRepositoryProvider).stats(period);
});

/// "Tvůj mix · X" na stránce kategorie (viz backend app/home/category_mixes.py).
final browseForYouProvider = FutureProvider.autoDispose.family<GenreForYou, String>((ref, id) {
  return ref.watch(browseRepositoryProvider).forYou(id);
});

final browseMixProvider = FutureProvider.autoDispose.family<HomePlaylistCard?, String>((ref, id) {
  return ref.watch(browseRepositoryProvider).mix(id);
});

final homeProvider = FutureProvider.autoDispose<List<HomeSection>>((ref) {
  return ref.watch(homeRepositoryProvider).home();
});

/// Připnuté do "Tvoje výběry" (playlisty, alba, chytré seznamy).
final quickPinsProvider = FutureProvider.autoDispose<PicksPins>((ref) {
  return ref.watch(homeRepositoryProvider).quickPins();
});

/// "Pokračovat v poslechu" -- načte se znovu při každé změně skladby (poslech
/// předchozí je tou dobou uložený).
final recentContextsProvider = FutureProvider.autoDispose<List<RecentContext>>((ref) {
  ref.watch(audioPlayerControllerProvider.select((s) => s.nowPlaying?.recordingId));
  // Selhání dřív jen tiše schovalo řadu "Pokračovat v poslechu" (živě na
  // iPhonu po updatu) -- do logu API, ať je vidět proč.
  return ref.watch(homeRepositoryProvider).recent().catchError((Object e) {
    diagReport('home-recent', '$e');
    throw e;
  });
});

/// Oblíbené skladby -- sdílené Knihovnou (karta + detail); dřív žily v Profilu.
final likedSongsProvider = FutureProvider.autoDispose<PlaylistDetailModel>((ref) async {
  // Lístek před requestem -- odpověď starší než právě dokončený lajk se zahodí.
  final ticket = ref.read(likedSongsControllerProvider.notifier).loadTicket();
  final playlist = await ref.watch(libraryRepositoryProvider).likedSongs();
  // Čerstvý seznam = čerstvá sada srdíček -- detail Oblíbených filtruje
  // podle sady, stará by schovala nově přidané (import, jiné zařízení).
  ref.read(likedSongsControllerProvider.notifier).replaceAll(playlist.items.map((r) => r.id).toSet(), ticket: ticket);
  return playlist;
});

final libraryRepositoryProvider = Provider<LibraryRepository>((ref) {
  return LibraryRepository(ref.watch(apiClientProvider));
});

final listensRepositoryProvider = Provider<ListensRepository>((ref) {
  return ListensRepository(ref.watch(apiClientProvider));
});

final lyricsRepositoryProvider = Provider<LyricsRepository>((ref) {
  return LyricsRepository(ref.watch(apiClientProvider));
});

final playlistsRepositoryProvider = Provider<PlaylistsRepository>((ref) {
  return PlaylistsRepository(ref.watch(apiClientProvider));
});

/// Seznam VLASTNÍCH playlistů uživatele -- sdílený mezi Knihovna tabem
/// ("Playlisty") a "Přidat do playlistu" sheetem (`widgets/add_to_playlist_sheet.dart`),
/// ať se po vytvoření/smazání playlistu obojí zdroj pravdy shodne po jednom
/// `ref.invalidate(myPlaylistsProvider)`, ne dvou nezávislých voláních API.
final myPlaylistsProvider = FutureProvider.autoDispose((ref) {
  return ref.watch(playlistsRepositoryProvider).list();
});

/// Detail jednoho playlistu -- tady (ne u obrazovky), ať ho po změně
/// (přidání ze sheetu, přejmenování, smazání) zneplatní i widgety mimo detail.
final playlistDetailProvider = FutureProvider.autoDispose.family<PlaylistDetailModel, String>((ref, playlistId) {
  return ref.watch(playlistsRepositoryProvider).get(playlistId);
});

/// Playlisty smazané / opuštěné v tomhle běhu appky -- otevřený detail pak
/// ukáže jasný stav místo akcí, které by na serveru selhaly.
final gonePlaylistsProvider = StateProvider<Set<String>>((ref) => const {});

/// Jedno WS spojení pro celou appku -- playback i provisioning controller
/// poslouchají stejný `events` stream (viz core/ws_client.dart).
final realtimeClientProvider = Provider<RealtimeClient>((ref) {
  final client = RealtimeClient(
    wsUrl: AppConfig.wsBaseUrl,
    deviceId: AppConfig.deviceId,
    deviceName: deviceName(),
  );
  ref.onDispose(client.dispose);
  return client;
});

final realtimeEventsProvider = StreamProvider<RealtimeEvent>((ref) {
  return ref.watch(realtimeClientProvider).events;
});
