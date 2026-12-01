(() => {
  const form = document.querySelector('.client-form');
  if (!form) return;

  const carSelect = form.querySelector('#id_carro');
  const carSearch = form.querySelector('#car-search');
  const noCarsFound = form.querySelector('#car-search-empty');
  const startDate = form.querySelector('#id_data_inicio');
  const endDate = form.querySelector('#id_data_fim');
  const totalInput = form.querySelector('#id_valor');
  const photo = document.getElementById('rental-car-photo');
  const carName = document.getElementById('rental-car-name');
  const dailyLabel = document.getElementById('rental-car-daily');
  const totalLabel = document.getElementById('rental-total');
  const calculationNote = document.getElementById('rental-calculation-note');
  const catalog = new Map(
    Array.from(document.querySelectorAll('#rental-car-catalog [data-car-id]'), (item) => [
      item.dataset.carId,
      item.dataset,
    ]),
  );
  const currency = new Intl.NumberFormat('pt-BR', {
    style: 'currency',
    currency: 'BRL',
  });

  function normalizeSearch(value) {
    return value
      .normalize('NFD')
      .replace(/[\u0300-\u036f]/g, '')
      .toLocaleLowerCase('pt-BR')
      .trim();
  }

  function filterCars() {
    const query = normalizeSearch(carSearch.value);
    let visibleCars = 0;

    Array.from(carSelect.options).forEach((option) => {
      if (!option.value) {
        option.hidden = false;
        return;
      }

      option.hidden = !normalizeSearch(option.textContent).includes(query);
      if (!option.hidden) visibleCars += 1;
    });

    const selectedOption = carSelect.selectedOptions[0];
    if (selectedOption && selectedOption.hidden) {
      carSelect.value = '';
      carSelect.dispatchEvent(new Event('change'));
    }

    noCarsFound.hidden = visibleCars > 0;
  }

  function rentalDays() {
    if (!startDate.value || !endDate.value) return null;
    const start = new Date(`${startDate.value}T00:00:00`);
    const end = new Date(`${endDate.value}T00:00:00`);
    const difference = Math.round((end - start) / 86400000);
    return difference < 0 ? null : Math.max(1, difference);
  }

  function updateCalculator() {
    const car = catalog.get(carSelect.value);
    if (car) {
      photo.src = car.carImage;
      photo.alt = `Foto do modelo ${car.carName}`;
      photo.hidden = false;
      carName.textContent = car.carName;
    } else {
      photo.hidden = true;
      carName.textContent = 'Selecione um carro';
    }

    const hasDailyPrice = Boolean(car && car.dailyPrice);
    totalInput.readOnly = hasDailyPrice;
    dailyLabel.textContent = hasDailyPrice
      ? `Diária: ${currency.format(Number(car.dailyPrice))}`
      : 'Diária não cadastrada; informe o valor manualmente.';

    if (!hasDailyPrice) {
      totalLabel.textContent = currency.format(Number(totalInput.value) || 0);
      calculationNote.textContent = 'Informe o valor total deste veículo.';
      return;
    }

    const days = rentalDays();
    if (days === null) {
      totalInput.value = '';
      totalLabel.textContent = currency.format(0);
      calculationNote.textContent = startDate.value && endDate.value
        ? 'A devolução prevista não pode ser anterior ao início.'
        : 'Selecione as datas para calcular o total.';
      return;
    }

    const dailyPrice = Number(car.dailyPrice);
    const total = dailyPrice * days;
    totalInput.value = total.toFixed(2);
    totalLabel.textContent = currency.format(total);
    calculationNote.textContent =
      `${days} ${days === 1 ? 'diária' : 'diárias'} × ${currency.format(dailyPrice)}`;
  }

  carSelect.addEventListener('change', updateCalculator);
  carSearch.addEventListener('input', filterCars);
  startDate.addEventListener('input', updateCalculator);
  endDate.addEventListener('input', updateCalculator);
  totalInput.addEventListener('input', updateCalculator);
  filterCars();
  updateCalculator();
})();
