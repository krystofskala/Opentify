import 'package:flutter_test/flutter_test.dart';
import 'package:opentify_client/models/availability.dart';
import 'package:opentify_client/models/recording_model.dart';
import 'package:opentify_client/widgets/track_collection.dart';

RecordingModel _r(String id, String title) => RecordingModel(id: id, title: title, availability: Availability.available);

void main() {
  final items = [_r('1', 'Beta'), _r('2', 'Alfa'), _r('3', 'Gama')];

  test('obrácený směr otočí řazení i původní pořadí', () {
    final c = TrackCollectionController();
    c.sort = TrackSort.title;
    expect(c.apply(items).map((r) => r.title), ['Alfa', 'Beta', 'Gama']);
    c.reversed = true;
    expect(c.apply(items).map((r) => r.title), ['Gama', 'Beta', 'Alfa']);
    c.sort = TrackSort.original;
    expect(c.apply(items).map((r) => r.id), ['3', '2', '1']);
    expect(c.isModified, isTrue);
  });

  test('seřazené serverem se už nepřeskládá', () {
    final c = TrackCollectionController(sortsOnServer: true);
    c.sort = TrackSort.title;
    c.reversed = true;
    expect(c.apply(items).map((r) => r.id), ['1', '2', '3']);
  });
}
