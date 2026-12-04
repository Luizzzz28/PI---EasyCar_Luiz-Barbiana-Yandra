from django.db import migrations


CARROS_DEMONSTRACAO_ADICIONAIS = [
    ('Dacia Duster', '199.00', 2024),
    ('Fiat Pulse', '169.00', 2022),
    ('Fiat Fastback', '199.00', 2024),
    ('Volkswagen Virtus', '179.00', 2023),
    ('Honda Fit', '149.00', 2020),
    ('Kia Sportage', '289.00', 2018),
    ('Volvo XC60', '459.00', 2018),
    ('Tesla Model 3', '499.00', 2024),
    ('Mazda 3', '229.00', 2025),
    ('Subaru Forester', '329.00', 2023),
]


def criar_carros_demo_adicionais(apps, schema_editor):
    Carro = apps.get_model('locadora', 'Carro')
    banco = schema_editor.connection.alias

    for indice, (modelo, diaria, ano) in enumerate(CARROS_DEMONSTRACAO_ADICIONAIS, start=21):
        if Carro.objects.using(banco).filter(modelo=modelo).exists():
            continue

        placa = f'DEM0{chr(ord("A") + indice - 1)}01'
        chassi = f'D3M{indice:014d}'
        if (
            Carro.objects.using(banco).filter(placa=placa).exists()
            or Carro.objects.using(banco).filter(chassi=chassi).exists()
        ):
            raise RuntimeError(f'Identificador de demonstração já cadastrado para {modelo}.')

        Carro.objects.using(banco).create(
            modelo=modelo,
            placa=placa,
            chassi=chassi,
            ano=ano,
            diaria=diaria,
            status='disponivel',
            eh_demonstracao=True,
        )


def remover_carros_demo_adicionais(apps, schema_editor):
    Carro = apps.get_model('locadora', 'Carro')
    banco = schema_editor.connection.alias
    placas = [
        f'DEM0{chr(ord("A") + indice - 1)}01'
        for indice in range(21, 21 + len(CARROS_DEMONSTRACAO_ADICIONAIS))
    ]
    Carro.objects.using(banco).filter(
        placa__in=placas,
        eh_demonstracao=True,
    ).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('locadora', '0006_carro_foto'),
    ]

    operations = [
        migrations.RunPython(criar_carros_demo_adicionais, remover_carros_demo_adicionais),
    ]
