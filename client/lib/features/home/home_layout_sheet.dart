import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:material_symbols_icons/symbols.dart';

import '../../state/providers.dart';
import '../../theme/design_tokens.dart';
import '../../widgets/glass/glass.dart';
import '../../widgets/toast.dart';
import '../profile/home_genres_sheet.dart';
import '../spoken/spoken_data.dart' show spokenHomeLayoutProvider;
import '../../widgets/state_views.dart';

/// Domů › Upravit: pořadí sekcí (přetažením) a které se ukazují. Ukládá se
/// k profilu (`PUT /home/layout`), platí na všech zařízeních. `spoken`:
/// totéž pro Domů mluveného slova (`/spoken/home/layout`).
Future<void> showHomeLayoutSheet(BuildContext context, {bool spoken = false}) =>
    showGlassSheet<void>(context, builder: (_) => _HomeLayoutSheet(spoken: spoken));

/// Pořadí sekcí po obnovení ze serveru tak, aby neuložené přeskládání
/// zůstalo (OA1-02-1): známé sekce v pořadí `previous`, sekce, které
/// přibyly (nový žánr), na své místo podle `fresh`, zmizelé vypadnou.
List<String> keepLayoutOrder(List<String> previous, List<String> fresh) {
  final freshSet = fresh.toSet();
  final result = [for (final id in previous) if (freshSet.contains(id)) id];
  final known = result.toSet();
  for (var i = 0; i < fresh.length; i++) {
    if (known.contains(fresh[i])) continue;
    result.insert(i < result.length ? i : result.length, fresh[i]);
  }
  return result;
}

class _Entry {
  _Entry(this.id, this.title, this.visible, this.mode);
  final String id;
  final String title;
  bool visible;
  // Podoba sekce, má-li volbu (Celá alba: "row" řada / "one" jedno album).
  String? mode;
}

class _HomeLayoutSheet extends ConsumerStatefulWidget {
  const _HomeLayoutSheet({required this.spoken});

  final bool spoken;

  @override
  ConsumerState<_HomeLayoutSheet> createState() => _HomeLayoutSheetState();
}

class _HomeLayoutSheetState extends ConsumerState<_HomeLayoutSheet> {
  List<_Entry>? _entries;
  String? _error;
  bool _saving = false;
  // Chytré seznamy sbalené, ať je vidět hlavně poskládání sekcí (Kryštof 16. 10.).
  bool _smartOpen = false;

  String get _path => widget.spoken ? '/spoken/home/layout' : '/home/layout';

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load() async {
    try {
      final json = await ref.read(apiClientProvider).getJson(_path);
      if (!mounted) return;
      setState(() {
        _entries = [
          for (final s in (json['sections'] as List<dynamic>? ?? const []).cast<Map<String, dynamic>>())
            _Entry(
              s['id'] as String,
              s['title'] as String? ?? '',
              s['visible'] as bool? ?? true,
              s['mode'] as String?,
            ),
        ];
      });
    } catch (e) {
      if (mounted) setState(() => _error = humanError(e));
    }
  }

  Future<void> _save({bool reset = false}) async {
    final entries = _entries;
    if (entries == null) return;
    setState(() => _saving = true);
    try {
      await ref.read(apiClientProvider).putJson(
            _path,
            body: reset
                ? {'order': <String>[], 'hidden': <String>[]}
                : {
                    'order': [for (final e in entries) e.id],
                    'hidden': [
                      for (final e in entries)
                        if (!e.visible) e.id
                    ],
                    'modes': {
                      for (final e in entries)
                        if (e.mode != null) e.id: e.mode
                    },
                  },
          );
      ref.invalidate(widget.spoken ? spokenHomeLayoutProvider : homeProvider);
      if (mounted) {
        Navigator.of(context).pop();
        showToast(ScaffoldMessenger.maybeOf(context), reset ? 'Domů je zase ve výchozím pořadí' : 'Domů upraveno');
      }
    } catch (e) {
      if (mounted) {
        setState(() {
          _saving = false;
          _error = humanError(e);
        });
      }
    }
  }

  Future<void> _editGenres() async {
    await showHomeGenresSheet(context);
    if (!mounted) return;
    // Žánry mohly přidat nebo ubrat sekce: načíst znovu, ale neuložené
    // přeskládání, skrytí a podobu sekcí nechat (dřív se tiše zahodily).
    final before = _entries;
    setState(() => _entries = null);
    await _load();
    final fresh = _entries;
    if (!mounted || before == null || fresh == null) return;
    final byId = {for (final e in fresh) e.id: e};
    final kept = {for (final e in before) e.id: e};
    setState(() {
      _entries = [
        for (final id in keepLayoutOrder([for (final e in before) e.id], [for (final e in fresh) e.id]))
          if (kept[id] case final old?)
            _Entry(id, byId[id]!.title, old.visible, old.mode)
          else
            byId[id]!,
      ];
    });
  }

  Future<void> _confirmReset() async {
    final ok = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('Vrátit Domů do výchozího stavu?'),
        content: const Text('Zruší se tvoje pořadí a skryté sekce. Žánry a připnuté výběry zůstanou.'),
        actions: [
          GlassButton(
            label: 'Zrušit',
            style: GlassButtonStyle.plain,
            compact: true,
            onPressed: () => Navigator.of(context).pop(false),
          ),
          GlassButton(label: 'Vrátit', destructive: true, compact: true, onPressed: () => Navigator.of(context).pop(true)),
        ],
      ),
    );
    if (ok == true && mounted) await _save(reset: true);
  }

  /// Chytré seznamy (Mix na teď, Před rokem, Shazam...) se připínají do
  /// "Tvoje výběry" -- tady jde vrátit odepnutý (jinak se připíná v menu).
  List<Widget> _smartLists(ThemeData theme) {
    if (widget.spoken) return const [];
    final pins = ref.watch(quickPinsProvider).valueOrNull;
    if (pins == null || pins.rails.isEmpty) return const [];
    return [
      const SizedBox(height: AppSpacing.sm),
      InkWell(
        onTap: () => setState(() => _smartOpen = !_smartOpen),
        borderRadius: BorderRadius.circular(AppRadii.xs),
        child: Padding(
          padding: const EdgeInsets.symmetric(vertical: AppSpacing.xxs),
          child: Row(
            children: [
              Expanded(child: Text('Chytré seznamy v Tvých výběrech', style: theme.textTheme.titleSmall)),
              Icon(_smartOpen ? Symbols.expand_less_rounded : Symbols.expand_more_rounded),
            ],
          ),
        ),
      ),
      if (_smartOpen) ...[
      const SizedBox(height: AppSpacing.xxs),
      Wrap(
        spacing: AppSpacing.xs,
        runSpacing: AppSpacing.xs,
        children: [
          for (final rail in pins.rails)
            FilterChip(
              label: Text(rail.title),
              selected: rail.pinned,
              onSelected: (on) async {
                final repo = ref.read(homeRepositoryProvider);
                try {
                  on ? await repo.pinQuick(rail.id, kind: 'rail') : await repo.unpinQuick(rail.id, kind: 'rail');
                } catch (_) {}
                ref.invalidate(quickPinsProvider);
                ref.invalidate(homeProvider);
              },
            ),
        ],
      ),
      ],
    ];
  }

  /// Pod seznamem sekcí: žánry a chytré seznamy.
  List<Widget> _extras(ThemeData theme) => [
        if (!widget.spoken) ...[
          const SizedBox(height: AppSpacing.sm),
          GlassButton(
            label: 'Přidat nebo odebrat žánry…',
            icon: Symbols.category_rounded,
            expand: true,
            onPressed: _saving ? null : _editGenres,
          ),
        ],
        ..._smartLists(theme),
      ];

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final entries = _entries;
    return GlassSheet(
      child: ConstrainedBox(
        constraints: BoxConstraints(maxHeight: MediaQuery.sizeOf(context).height * 0.92),
        child: Padding(
          padding: const EdgeInsets.fromLTRB(AppSpacing.lg, AppSpacing.sm, AppSpacing.lg, AppSpacing.md),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Text(widget.spoken ? 'Upravit Domů mluveného slova' : 'Upravit Domů', style: theme.textTheme.titleLarge),
              const SizedBox(height: AppSpacing.xxs),
              Text(
                'Přetažením změníš pořadí sekcí, vypínačem je skryješ.',
                style: theme.textTheme.bodySmall?.copyWith(color: theme.colorScheme.onSurfaceVariant),
              ),
              const SizedBox(height: AppSpacing.sm),
              if (_error != null)
                Text('Nepodařilo se: $_error', style: TextStyle(color: theme.colorScheme.error))
              else if (entries == null)
                const Padding(
                  padding: EdgeInsets.all(AppSpacing.lg),
                  child: Center(child: CircularProgressIndicator()),
                )
              else
                // Sekce, žánry i chytré seznamy scrollují jako jeden celek (footer),
                // pevná jsou jen tlačítka dole -- na nízkém displeji (iPhone SE)
                // chipy zakrývaly celý seznam (Kryštof 16. 10.).
                Flexible(
                  child: ReorderableListView.builder(
                    shrinkWrap: true,
                    buildDefaultDragHandles: false,
                    footer: Column(
                      crossAxisAlignment: CrossAxisAlignment.stretch,
                      children: _extras(theme),
                    ),
                    itemCount: entries.length,
                    onReorderItem: (from, to) => setState(() => entries.insert(to, entries.removeAt(from))),
                    itemBuilder: (context, i) {
                      final e = entries[i];
                      return Material(
                        key: ValueKey(e.id),
                        type: MaterialType.transparency,
                        child: ListTile(
                          contentPadding: EdgeInsets.zero,
                          leading: ReorderableDragStartListener(
                            index: i,
                            child: const Padding(
                              padding: EdgeInsets.all(AppSpacing.xs),
                              child: Icon(Symbols.drag_indicator_rounded),
                            ),
                          ),
                          title: Text(
                            e.title,
                            style: e.visible
                                ? null
                                : TextStyle(color: theme.colorScheme.onSurfaceVariant.withValues(alpha: 0.6)),
                          ),
                          // Celá alba: řada, nebo jedno album na celý poslech.
                          subtitle: e.mode == null || !e.visible
                              ? null
                              : Padding(
                                  padding: const EdgeInsets.only(top: AppSpacing.xxs),
                                  child: Align(
                                    alignment: Alignment.centerLeft,
                                    child: GlassSegmentedControl<String>(
                                      segments: const [
                                        GlassSegment(value: 'row', label: 'Řada'),
                                        GlassSegment(value: 'one', label: 'Jedno album'),
                                      ],
                                      selected: e.mode!,
                                      onChanged: (m) => setState(() => e.mode = m),
                                    ),
                                  ),
                                ),
                          trailing: Switch(
                            value: e.visible,
                            onChanged: (on) => setState(() => e.visible = on),
                          ),
                        ),
                      );
                    },
                  ),
                ),
              if (entries == null) ..._extras(theme),
              const SizedBox(height: AppSpacing.xs),
              Row(
                children: [
                  Expanded(
                    child: GlassButton(
                      label: 'Výchozí',
                      expand: true,
                      onPressed: _saving || entries == null ? null : _confirmReset,
                    ),
                  ),
                  const SizedBox(width: AppSpacing.xs),
                  Expanded(
                    flex: 2,
                    child: GlassButton(
                      label: _saving ? 'Ukládám…' : 'Uložit',
                      style: GlassButtonStyle.prominent,
                      expand: true,
                      onPressed: _saving || entries == null ? null : _save,
                    ),
                  ),
                ],
              ),
            ],
          ),
        ),
      ),
    );
  }
}
