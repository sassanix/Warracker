const getContainer = (c) => c || document.getElementById('serialNumbersContainer');

function addSerialNumberInput(container) {
    container = getContainer(container);
    if (!container) return;
    const div = document.createElement('div');
    div.className = 'serial-number-input d-flex mb-2';
    const input = document.createElement('input');
    input.type = 'text';
    input.className = 'form-control';
    input.name = 'serial_numbers[]';
    input.placeholder = window.i18next?.t('warranties.enter_serial_number') || 'Enter serial number';
    div.appendChild(input);

    if (container.querySelectorAll('.serial-number-input').length > 0) {
        const removeBtn = document.createElement('button');
        removeBtn.type = 'button';
        removeBtn.className = 'btn btn-sm btn-danger remove-serial';
        removeBtn.innerHTML = '<i class="fas fa-times"></i>';
        removeBtn.addEventListener('click', () => container.removeChild(div));
        div.appendChild(removeBtn);
    }

    const addButton = container.querySelector('.add-serial');
    if (addButton) {
        container.insertBefore(div, addButton);
    } else {
        container.appendChild(div);
        const newAddBtn = document.createElement('button');
        newAddBtn.type = 'button';
        newAddBtn.className = 'btn btn-sm btn-secondary add-serial';
        newAddBtn.innerHTML = '<i class="fas fa-plus"></i> ' + (window.i18next?.t('warranties.add_serial_number') || 'Add Serial Number');
        newAddBtn.addEventListener('click', () => addSerialNumberInput(container));
        container.appendChild(newAddBtn);
    }
}

const removeSerialNumberInput = (el) => el?.parentNode?.remove();
const clearSerialNumbers = (c) => { const el = getContainer(c); if (el) el.innerHTML = ''; };
const getSerialNumbers = (c) => {
    const el = getContainer(c);
    if (!el) return [];
    return Array.from(el.querySelectorAll('input[name="serial_numbers[]"]')).map((i) => i.value?.trim()).filter(Boolean);
};

function setSerialNumbers(serialNumbers, container) {
    container = getContainer(container);
    if (!container) return;
    clearSerialNumbers(container);
    if (serialNumbers?.length) {
        serialNumbers.forEach((sn) => {
            addSerialNumberInput(container);
            const inputs = container.querySelectorAll('input[name="serial_numbers[]"]');
            if (inputs.length) inputs[inputs.length - 1].value = sn;
        });
    } else {
        addSerialNumberInput(container);
    }
}

export { addSerialNumberInput, removeSerialNumberInput, clearSerialNumbers, getSerialNumbers, setSerialNumbers };

if (typeof window !== 'undefined') {
    window.serialNumbers = { add: addSerialNumberInput, remove: removeSerialNumberInput, clear: clearSerialNumbers, get: getSerialNumbers, set: setSerialNumbers };
    Object.assign(window, { addSerialNumberInput, removeSerialNumberInput, clearSerialNumbers, getSerialNumbers, setSerialNumbers });
}
