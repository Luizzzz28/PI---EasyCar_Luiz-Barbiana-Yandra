from datetime import timedelta
from decimal import Decimal
from io import BytesIO
from tempfile import TemporaryDirectory

from django.contrib.auth.models import Group, User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from locadora.models import Aluguel, Carro, Multa, PerfilCliente
from locadora.permissions import GRUPO_CLIENTES, GRUPO_FUNCIONARIOS


def sample_car_photo():
    buffer = BytesIO()
    Image.new('RGB', (2, 2), color='blue').save(buffer, format='PNG')
    return SimpleUploadedFile('carro.png', buffer.getvalue(), content_type='image/png')


class DashboardIntegrationTests(TestCase):
    def setUp(self):
        funcionarios, _ = Group.objects.get_or_create(name=GRUPO_FUNCIONARIOS)
        self.funcionario = User.objects.create_user('funcionario', password='Senha-forte-123')
        self.funcionario.groups.add(funcionarios)
        self.client.force_login(self.funcionario)

    def _create_overdue_rental(self, username='cliente_atrasado'):
        cliente_user = User.objects.create_user(username, first_name='Cliente', last_name='Atrasado')
        perfil = PerfilCliente.objects.create(
            user=cliente_user,
            cnh='12345678901',
            telefone='61999990000',
            endereco='Rua de teste, 1',
        )
        carro = Carro.objects.create(
            modelo='Fiat Argo',
            placa='ATR1S23',
            ano=2024,
            diaria=Decimal('150.00'),
            status=Carro.Status.ALUGADO,
        )
        hoje = timezone.localdate()
        aluguel = Aluguel.objects.create(
            perfil_cliente=perfil,
            carro=carro,
            funcionario=self.funcionario,
            data_inicio=hoje - timedelta(days=5),
            data_fim=hoje - timedelta(days=2),
            valor=Decimal('750.00'),
        )
        return perfil, carro, aluguel

    def test_dashboard_and_catalogue_read_the_root_database(self):
        carro = Carro.objects.create(
            modelo='Toyota Corolla',
            placa='ABC1D23',
            chassi='1HGCM82633A004352',
            ano=2024,
            diaria=Decimal('250.00'),
        )
        response = self.client.get('/carros/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Toyota Corolla')
        self.assertNotContains(response, 'ABC1D23')
        self.assertEqual(len(response.context['carros']), 30)
        carro_tela = next(item for item in response.context['carros'] if item.id == carro.pk)
        self.assertEqual(carro_tela.diaria, Decimal('250.00'))
        self.assertEqual(carro_tela.diaria_label, 'Diária cadastrada')
        self.assertEqual(carro_tela.categoria, 'Sedã')
        self.assertEqual(
            sum(item.nome == carro.modelo for item in response.context['carros']),
            1,
        )
        self.assertTrue(carro_tela.alugavel)
        self.assertEqual(response.context['veiculos_reais'], 1)
        self.assertEqual(response.context['unidades_demo'], 29)

        dashboard = self.client.get('/')
        self.assertEqual(dashboard.status_code, 200)
        self.assertContains(dashboard, 'Enterprise Aluguel de carros')
        self.assertContains(dashboard, 'Toyota Corolla')
        self.assertEqual(dashboard.context['carros_count'], 1)
        self.assertEqual(dashboard.context['carros_demo_count'], 29)
        self.assertEqual(Carro.objects.get(pk=carro.pk).diaria, Decimal('250.00'))

    def test_catalog_shows_demo_units_with_rent_action_and_photo_credits(self):
        response = self.client.get('/carros/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context['carros']), 30)
        self.assertContains(response, 'Toyota Corolla')
        self.assertContains(response, 'R$ 249,00')
        self.assertContains(response, 'Diária de demonstração')
        self.assertContains(response, 'Disponível · demonstração')
        self.assertContains(response, 'Alugar este carro')
        self.assertTrue(all(carro.credito.description_url for carro in response.context['carros']))
        self.assertTrue(all(carro.eh_demonstracao for carro in response.context['carros']))

    def test_catalog_search_filters_by_name_and_keeps_query(self):
        response = self.client.get('/carros/?q=hOnDa')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [carro.nome for carro in response.context['carros']],
            ['Honda Civic', 'Honda Fit', 'Honda HR-V'],
        )
        self.assertContains(response, 'value="hOnDa"')
        self.assertContains(response, 'class="catalog-heading-search"')
        self.assertContains(response, '3 resultados')
        self.assertNotContains(response, 'Toyota Corolla')

    def test_catalog_search_shows_empty_state_when_no_car_matches(self):
        response = self.client.get('/carros/?q=modelo-inexistente')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['quantidade_resultados'], 0)
        self.assertContains(response, 'Nenhum carro encontrado para')
        self.assertContains(response, 'Limpar pesquisa')

    def test_catalog_includes_ten_additional_real_demo_cars_with_credited_photos(self):
        response = self.client.get('/carros/')
        catalog = {carro.nome: carro for carro in response.context['carros']}
        additions = (
            ('Dacia Duster', 'dacia-duster'),
            ('Fiat Pulse', 'fiat-pulse'),
            ('Fiat Fastback', 'fiat-fastback'),
            ('Volkswagen Virtus', 'volkswagen-virtus'),
            ('Honda Fit', 'honda-fit'),
            ('Kia Sportage', 'kia-sportage'),
            ('Volvo XC60', 'volvo-xc60'),
            ('Tesla Model 3', 'tesla-model-3'),
            ('Mazda 3', 'mazda-3'),
            ('Subaru Forester', 'subaru-forester'),
        )

        self.assertEqual(response.status_code, 200)
        for modelo, slug in additions:
            with self.subTest(modelo=modelo):
                carro = catalog[modelo]
                self.assertTrue(carro.eh_frota)
                self.assertTrue(carro.eh_demonstracao)
                self.assertEqual(carro.imagem, f'core/img/cars/{slug}.jpg')
                self.assertTrue(carro.credito.description_url)
                self.assertTrue(carro.credito.license_url)
                self.assertTrue(Carro.objects.filter(modelo=modelo, eh_demonstracao=True).exists())

    def test_rent_action_is_only_available_to_employees(self):
        self.client.logout()

        response = self.client.get('/carros/')

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'Alugar este carro')
        self.assertContains(response, 'a equipe pode registrar um aluguel de teste')

    def test_non_catalogue_vehicle_is_kept_with_the_reference_models(self):
        carro = Carro.objects.create(
            modelo='Volvo XC40',
            placa='XYZ1A23',
            ano=2025,
            diaria=Decimal('350.00'),
        )

        response = self.client.get('/carros/')

        self.assertEqual(len(response.context['carros']), 31)
        carro_tela = next(item for item in response.context['carros'] if item.id == carro.pk)
        self.assertEqual(carro_tela.diaria, Decimal('350.00'))
        self.assertEqual(carro_tela.status, 'Disponível')
        self.assertTrue(carro_tela.alugavel)

    def test_delay_rates_include_reference_catalog_models(self):
        response = self.client.get('/taxas-atraso/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context['carros']), 30)
        self.assertContains(response, 'Toyota Corolla')
        self.assertContains(response, 'R$ 24,90')
        self.assertContains(response, 'R$ 273,90')

    def test_vehicle_form_saves_plate_chassis_and_daily_rate(self):
        response = self.client.post('/carros/novo/', {
            'modelo': 'Honda Civic',
            'placa': 'abc-1d23',
            'chassi': '1HGCM82633A004353',
            'ano': 2023,
            'diaria': '220.00',
        })
        self.assertEqual(response.status_code, 302, response.content)
        self.assertRedirects(response, '/carros/')
        carro = Carro.objects.get(placa='ABC1D23')
        self.assertEqual(carro.chassi, '1HGCM82633A004353')
        self.assertEqual(carro.status, Carro.Status.DISPONIVEL)

    def test_vehicle_form_uploads_and_displays_photo(self):
        with TemporaryDirectory() as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                response = self.client.post('/carros/novo/', {
                    'modelo': 'Toyota Corolla',
                    'placa': 'PIC1T23',
                    'chassi': '1HGCM82633A004354',
                    'ano': 2024,
                    'diaria': '250.00',
                    'foto': sample_car_photo(),
                })

                self.assertRedirects(response, '/carros/')
                carro = Carro.objects.get(placa='PIC1T23')
                with carro.foto.open('rb') as arquivo_foto:
                    with Image.open(arquivo_foto) as foto_salva:
                        self.assertEqual(foto_salva.format, 'PNG')

                catalogo = self.client.get('/carros/')
                self.assertContains(catalogo, f'/carros/{carro.pk}/foto/')

                aluguel = self.client.get(f'/alugueis/novo/?carro={carro.pk}')
                self.assertContains(aluguel, f'/carros/{carro.pk}/foto/')

                foto = self.client.get(reverse('foto-carro', args=[carro.pk]))
                self.assertEqual(foto.status_code, 200)
                self.assertEqual(foto['Content-Type'], 'image/png')
                conteudo_foto = b''.join(foto.streaming_content)
                foto.close()
                self.assertTrue(conteudo_foto.startswith(b'\x89PNG\r\n\x1a\n'))

    def test_new_rental_uses_the_root_service_and_marks_car_unavailable(self):
        clientes, _ = Group.objects.get_or_create(name=GRUPO_CLIENTES)
        user = User.objects.create_user('cliente', first_name='Maria', last_name='Silva')
        user.groups.add(clientes)
        perfil = PerfilCliente.objects.create(
            user=user,
            cnh='12345678901',
            telefone='61999990000',
            endereco='Rua A, 10',
        )
        carro = Carro.objects.create(modelo='Fiat Argo', placa='DEF1G23', ano=2022)
        response = self.client.post('/alugueis/novo/', {
            'perfil_cliente': perfil.pk,
            'carro': carro.pk,
            'data_inicio': '2026-11-15',
            'data_fim': '2026-11-18',
            'valor': '450.00',
        })
        self.assertRedirects(response, '/')
        aluguel = Aluguel.objects.get()
        self.assertEqual(aluguel.carro, carro)
        self.assertEqual(aluguel.valor, Decimal('450.00'))
        carro.refresh_from_db()
        self.assertEqual(carro.status, Carro.Status.ALUGADO)

    def test_new_rental_calculates_total_from_daily_rate_on_the_server(self):
        cliente = User.objects.create_user('cliente_calculo')
        PerfilCliente.objects.create(
            user=cliente,
            cnh='12345678901',
            telefone='61999990000',
            endereco='Rua de teste, 1',
        )
        carro = Carro.objects.create(
            modelo='Fiat Argo',
            placa='JKL1M23',
            ano=2024,
            diaria=Decimal('150.00'),
        )

        response = self.client.post('/alugueis/novo/', {
            'perfil_cliente': PerfilCliente.objects.get(user=cliente).pk,
            'carro': carro.pk,
            'data_inicio': '2026-11-15',
            'data_fim': '2026-11-18',
            'valor': '1.00',
        })

        self.assertRedirects(response, '/')
        self.assertEqual(Aluguel.objects.get().valor, Decimal('450.00'))

    def test_rental_vehicle_choices_show_only_the_model_name(self):
        cliente = User.objects.create_user('cliente_teste')
        PerfilCliente.objects.create(
            user=cliente,
            cnh='12345678901',
            telefone='61999990000',
            endereco='Rua de teste, 1',
        )
        response = self.client.get('/alugueis/novo/')
        carro = Carro.objects.get(modelo='Ford Mustang', eh_demonstracao=True)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'<option value="{carro.pk}">{carro.modelo}</option>', html=True)
        self.assertNotContains(response, f'{carro.modelo} ({carro.placa})')
        self.assertContains(response, 'id="car-search"')
        self.assertContains(response, 'placeholder="Digite o modelo do carro"')
        self.assertContains(response, 'id="rental-car-photo"')
        self.assertContains(response, 'id="rental-total"')
        self.assertContains(response, 'core/js/novo_aluguel.js')
        self.assertContains(response, 'core/img/cars/ford-mustang.jpg')

    def test_client_form_creates_root_user_and_profile(self):
        response = self.client.post('/clientes/', {
            'nome': 'Ana Souza',
            'username': 'ana.souza',
            'password': 'Xy!9_Locadora_Forte_2026',
            'cnh': '12345678901',
            'telefone': '(61) 99999-1234',
            'endereco': 'Rua das Flores, 10',
        })
        self.assertRedirects(response, '/clientes/')
        perfil = PerfilCliente.objects.select_related('user').get()
        self.assertEqual(perfil.user.get_full_name(), 'Ana Souza')
        self.assertTrue(perfil.user.groups.filter(name=GRUPO_CLIENTES).exists())
        self.assertEqual(perfil.telefone, '61999991234')

    def test_clients_page_links_to_overdue_fine_registration(self):
        perfil, _, _ = self._create_overdue_rental()

        response = self.client.get('/clientes/')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'/clientes/{perfil.pk}/multa-atraso/')
        self.assertContains(response, 'Registrar multa por atraso')

    def test_registering_fine_finalizes_rental_and_releases_car(self):
        perfil, carro, aluguel = self._create_overdue_rental()

        response = self.client.post(reverse('nova-multa-atraso', args=[perfil.pk]), {
            'aluguel': aluguel.pk,
            'dias_atrasos': 2,
            'valor': '330.00',
            'data_infracao': timezone.localdate().isoformat(),
            'motivo': 'Atraso na devolução',
        })

        self.assertRedirects(response, '/clientes/')
        multa = Multa.objects.get()
        self.assertEqual(multa.aluguel, aluguel)
        self.assertEqual(multa.valor, Decimal('330.00'))
        self.assertEqual(multa.dias_atrasos, 2)
        aluguel.refresh_from_db()
        carro.refresh_from_db()
        self.assertEqual(aluguel.status, Aluguel.Status.FINALIZADO)
        self.assertEqual(carro.status, Carro.Status.DISPONIVEL)

    def test_customer_without_overdue_rental_cannot_register_a_fine(self):
        user = User.objects.create_user('cliente_sem_atraso')
        perfil = PerfilCliente.objects.create(
            user=user,
            cnh='12345678901',
            telefone='61999990000',
            endereco='Rua de teste, 1',
        )

        response = self.client.get(reverse('nova-multa-atraso', args=[perfil.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'não possui aluguel ativo com devolução atrasada')
        self.assertNotContains(response, 'Registrar multa</button>')
        self.assertEqual(Multa.objects.count(), 0)

    def test_dashboard_requires_staff_group(self):
        self.client.logout()
        self.assertEqual(self.client.get('/').status_code, 302)
        visitante = User.objects.create_user('visitante', password='senha')
        self.client.force_login(visitante)
        self.assertEqual(self.client.get('/').status_code, 403)


class AdminThemeTests(TestCase):
    def test_admin_login_uses_enterprise_brand_and_styles(self):
        response = self.client.get('/admin/login/')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Enterprise Aluguel de carros')
        self.assertContains(response, 'core/css/admin.css')


class AluguelAdminReportTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser('relatorios', password='Senha-forte-123')
        self.client.force_login(self.admin)
        perfil_user = User.objects.create_user('cliente_relatorio', first_name='Cliente', last_name='Relatório')
        self.perfil = PerfilCliente.objects.create(
            user=perfil_user,
            cnh='12345678901',
            telefone='61999990000',
            endereco='Rua de teste, 1',
        )
        self.today = timezone.localdate()
        self.cars = [
            Carro.objects.create(modelo=modelo, placa=placa, ano=2024)
            for modelo, placa in (
                ('Carro atual', 'CUR1RNT'),
                ('Carro semana passada', 'WEE1KLY'),
                ('Carro mês passado', 'MON1THY'),
            )
        ]
        datas = (
            self.today,
            self.today - timedelta(days=7),
            self.today.replace(day=1) - timedelta(days=8),
        )
        for index, (carro, data_inicio) in enumerate(zip(self.cars, datas), start=1):
            Aluguel.objects.create(
                perfil_cliente=self.perfil,
                carro=carro,
                funcionario=self.admin,
                data_inicio=data_inicio,
                data_fim=data_inicio + timedelta(days=2),
                valor=Decimal(f'{index * 100}.00'),
                status=Aluguel.Status.FINALIZADO,
            )

    def test_aluguel_changelist_exposes_weekly_and_monthly_csv_reports(self):
        response = self.client.get(reverse('admin:locadora_aluguel_changelist'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Relatórios automáticos de aluguéis')
        self.assertContains(response, 'Baixar relatório semanal (CSV)')
        self.assertContains(response, 'Baixar relatório mensal (CSV)')

    def test_admin_reports_update_when_a_rental_is_registered(self):
        carro = Carro.objects.create(modelo='Carro novo', placa='NEW1RNT', ano=2025)
        Aluguel.objects.create(
            perfil_cliente=self.perfil,
            carro=carro,
            funcionario=self.admin,
            data_inicio=self.today,
            data_fim=self.today + timedelta(days=2),
            valor=Decimal('50.00'),
        )

        response = self.client.get(reverse('admin:locadora_aluguel_changelist'))

        self.assertEqual(response.status_code, 200)
        weekly = response.context['weekly_report_summary']
        monthly = response.context['monthly_report_summary']
        self.assertEqual(weekly['quantidade'], 2)
        self.assertEqual(weekly['total'], Decimal('150.00'))
        self.assertEqual(monthly['quantidade'], 2)
        self.assertEqual(monthly['total'], Decimal('150.00'))
        self.assertContains(response, 'NEW1RNT')

    def test_weekly_report_contains_only_rentals_started_this_week(self):
        response = self.client.get(reverse('admin:locadora_aluguel_report_weekly'))
        content = response.content.decode('utf-8-sig')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'text/csv; charset=utf-8')
        self.assertIn('CUR1RNT', content)
        self.assertNotIn('WEE1KLY', content)
        self.assertNotIn('MON1THY', content)
        self.assertIn('Quantidade de aluguéis;1', content)
        self.assertIn('Valor total (R$);100,00', content)

    def test_monthly_report_excludes_rentals_started_in_the_previous_month(self):
        response = self.client.get(reverse('admin:locadora_aluguel_report_monthly'))
        content = response.content.decode('utf-8-sig')

        self.assertEqual(response.status_code, 200)
        self.assertIn('CUR1RNT', content)
        self.assertNotIn('MON1THY', content)

    def test_staff_without_aluguel_permission_cannot_download_report(self):
        self.client.force_login(User.objects.create_user('sem_permissao', is_staff=True))

        response = self.client.get(reverse('admin:locadora_aluguel_report_weekly'))

        self.assertEqual(response.status_code, 403)
