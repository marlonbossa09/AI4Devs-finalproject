import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:smartwork/app.dart';
import 'package:smartwork/core/errors/api_error.dart';
import 'package:smartwork/features/auth/domain/entities/session.dart';
import 'package:smartwork/features/auth/presentation/providers/auth_repository.dart';
import 'package:smartwork/features/logbook/presentation/providers/logbook_repository.dart';
import 'package:smartwork/features/team/presentation/providers/team_repository.dart';
import 'package:smartwork/features/team_admin/data/team_admin_remote.dart';
import 'package:smartwork/main.dart' show noAutomaticRetry;

import '../helpers/fakes.dart';
import '../helpers/fonts.dart';
import '../helpers/team_fakes.dart';

/// Gestión del equipo (M1-11 a M1-13): solo un supervisor la ve; crear un colaborador pide su código de primer acceso y lo muestra UNA vez; los errores
/// del servidor se dicen con un mensaje fijo y lo escrito se conserva; finalizar pide confirmación. El servidor decide todo: aquí se comprueba lo que la pantalla hace con sus respuestas.

class FakeTeamAdmin implements TeamAdminRemote {
  final List<String> calls = [];
  ApiError? createError;
  ApiError? codeError;
  DateTime endsOn = DateTime.utc(2026, 11, 7);

  @override
  Future<String> createCollaborator({required String name, required String accessId}) async {
    calls.add('create $name|$accessId');
    final error = createError;
    if (error != null) throw error;
    return 'p9';
  }

  @override
  Future<FirstAccessCode> issueFirstAccessCode(String personId) async {
    calls.add('code $personId');
    final error = codeError;
    if (error != null) throw error;
    return FirstAccessCode(code: 'ABCD1-EFGH2-JKLM3', expiresAt: DateTime.utc(2026, 11, 7, 12));
  }

  @override
  Future<DateTime> endMembership(String personId) async {
    calls.add('end $personId');
    return endsOn;
  }
}

Future<void> pumpApp(WidgetTester tester, FakeTeamAdmin admin, {Role role = Role.supervisor, Size size = const Size(1400, 1000)}) async {
  tester.view.physicalSize = size;
  tester.view.devicePixelRatio = 1;
  addTearDown(tester.view.reset);
  await tester.pumpWidget(
    ProviderScope(
      retry: noAutomaticRetry,
      overrides: [
        authRepositoryProvider.overrideWithValue(FakeAuthRepository(session: sampleSession(role: role))),
        logbookRepositoryProvider.overrideWithValue(FakeLogbookRepository()),
        teamRepositoryProvider.overrideWithValue(FakeTeamRepository()),
        teamAdminRemoteProvider.overrideWithValue(admin),
      ],
      child: const SmartworkApp(webFonts: false),
    ),
  );
  await tester.pumpAndSettle();
}

Future<void> open(WidgetTester tester) async {
  if (find.byKey(const Key('menu-toggle')).evaluate().isNotEmpty) {
    await tester.tap(find.byKey(const Key('menu-toggle')));
    await tester.pumpAndSettle();
  }
  await tester.tap(find.byKey(const Key('nav-team-management')));
  await tester.pumpAndSettle();
}

Future<void> fill(WidgetTester tester, {String name = 'Luis Prueba', String id = 'luis.prueba'}) async {
  await tester.enterText(find.byKey(const Key('new-member-name')), name);
  await tester.enterText(find.byKey(const Key('new-member-id')), id);
}

Future<void> submit(WidgetTester tester) async {
  await tester.ensureVisible(find.byKey(const Key('new-member-submit')));
  await tester.tap(find.byKey(const Key('new-member-submit')));
  await tester.pumpAndSettle();
}

void main() {
  setUpAll(loadTestFonts);

  testWidgets('only a supervisor is offered the screen; a collaborator has no entry for it', (tester) async {
    await pumpApp(tester, FakeTeamAdmin(), role: Role.collaborator);
    expect(find.byKey(const Key('nav-team-management')), findsNothing);
    await pumpApp(tester, FakeTeamAdmin());
    expect(find.byKey(const Key('nav-team-management')), findsOneWidget);
  });

  testWidgets('it lists the members, with actions only on collaborators and never on a supervisor', (tester) async {
    await pumpApp(tester, FakeTeamAdmin());
    await open(tester);
    expect(find.text('Gestión del equipo'), findsWidgets);
    expect(find.byKey(const Key('member-p2')), findsOneWidget);
    expect(find.byKey(const Key('member-code-p2')), findsOneWidget);
    expect(find.byKey(const Key('member-end-p2')), findsOneWidget);
    expect(find.byKey(const Key('member-code-p3')), findsNothing); // Sara is a supervisor
    expect(find.byKey(const Key('member-end-p3')), findsNothing);
  });

  testWidgets('creating a collaborator sends only a name and an access identifier, then shows the code ONCE', (tester) async {
    final admin = FakeTeamAdmin();
    await pumpApp(tester, admin);
    await open(tester);
    await fill(tester);
    await submit(tester);
    expect(admin.calls, ['create Luis Prueba|luis.prueba', 'code p9']);
    expect(find.byKey(const Key('code-dialog')), findsOneWidget);
    expect(find.text('ABCD1-EFGH2-JKLM3'), findsOneWidget);
    expect(find.textContaining('Se muestra una sola vez'), findsOneWidget);
    await tester.tap(find.byKey(const Key('code-done')));
    await tester.pumpAndSettle();
    expect(find.text('ABCD1-EFGH2-JKLM3'), findsNothing); // nowhere else on the screen
    expect(tester.widget<TextField>(find.byKey(const Key('new-member-name'))).controller!.text, isEmpty); // the form is ready for the next one
  });

  testWidgets('an empty form is not sent and says what is missing', (tester) async {
    final admin = FakeTeamAdmin();
    await pumpApp(tester, admin);
    await open(tester);
    await submit(tester);
    expect(admin.calls, isEmpty);
    expect(find.text('Escribe el nombre de la persona.'), findsOneWidget);
    expect(find.text('Escribe el identificador con el que iniciará sesión.'), findsOneWidget);
  });

  testWidgets('a duplicated identifier is explained in fixed words and what was typed is kept', (tester) async {
    final admin = FakeTeamAdmin()..createError = const ApiError(code: 'IDENTIFICADOR_DUPLICADO', message: 'DETALLE-DEL-SERVIDOR', status: 409);
    await pumpApp(tester, admin);
    await open(tester);
    await fill(tester);
    await submit(tester);
    expect(find.text('Ese identificador de acceso ya existe. Elige otro.'), findsOneWidget);
    expect(find.textContaining('DETALLE-DEL-SERVIDOR'), findsNothing);
    expect(tester.widget<TextField>(find.byKey(const Key('new-member-id'))).controller!.text, 'luis.prueba');
    expect(find.byKey(const Key('code-dialog')), findsNothing);
  });

  testWidgets('when the person is created but the code fails, it says so and the code can be asked again from the list', (tester) async {
    final admin = FakeTeamAdmin()..codeError = const ApiError(code: 'ERROR_INTERNO', message: 'x', status: 500);
    await pumpApp(tester, admin);
    await open(tester);
    await fill(tester);
    await submit(tester);
    expect(find.textContaining('Luis Prueba se creó, pero no se pudo emitir su código'), findsOneWidget);
    expect(find.byKey(const Key('code-dialog')), findsNothing);
    admin.codeError = null;
    await tester.tap(find.byKey(const Key('member-code-p2')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('code-dialog')), findsOneWidget);
  });

  testWidgets('ending a membership asks first, and cancelling sends nothing', (tester) async {
    final admin = FakeTeamAdmin();
    await pumpApp(tester, admin);
    await open(tester);
    await tester.tap(find.byKey(const Key('member-end-p2')));
    await tester.pumpAndSettle();
    expect(find.text('¿Finalizar la pertenencia?'), findsOneWidget);
    await tester.tap(find.text('Cancelar'));
    await tester.pumpAndSettle();
    expect(admin.calls, isEmpty);
    await tester.tap(find.byKey(const Key('member-end-p2')));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Finalizar pertenencia').last);
    await tester.pumpAndSettle();
    expect(admin.calls, ['end p2']);
    expect(find.textContaining('finaliza el 07/11/2026'), findsOneWidget);
  });

  testWidgets('it fits tablet and phone without overflowing', (tester) async {
    for (final size in const [Size(900, 1000), Size(400, 900)]) {
      await pumpApp(tester, FakeTeamAdmin(), size: size);
      await open(tester);
      expect(find.byKey(const Key('new-member-submit')), findsOneWidget);
      expect(tester.takeException(), isNull);
    }
  });
}
