(function () {
  'use strict';

  function formatDateInput(input) {
    var digits = input.value.replace(/\D/g, '').slice(0, 8);
    if (digits.length > 4) {
      input.value = digits.slice(0, 2) + '/' + digits.slice(2, 4) + '/' + digits.slice(4);
    } else if (digits.length > 2) {
      input.value = digits.slice(0, 2) + '/' + digits.slice(2);
    } else {
      input.value = digits;
    }
  }

  function addYearPicker(calendarBox, calendar, input) {
    if (calendarBox.querySelector('.kkm-calendar-year')) return;
    var controls = document.createElement('div');
    controls.className = 'kkm-calendar-year';
    var month = document.createElement('select');
    var year = document.createElement('select');
    month.setAttribute('aria-label', 'Select month');
    year.setAttribute('aria-label', 'Select year');
    for (var i = 0; i < 12; i++) {
      var monthOption = document.createElement('option');
      monthOption.value = String(i + 1);
      monthOption.textContent = new Date(2000, i, 1).toLocaleString('en', {month: 'long'});
      month.appendChild(monthOption);
    }
    for (var y = 1900; y <= 2100; y++) {
      var yearOption = document.createElement('option');
      yearOption.value = String(y);
      yearOption.textContent = String(y);
      year.appendChild(yearOption);
    }
    function sync() {
      month.value = String(calendar.currentMonth);
      year.value = String(calendar.currentYear);
    }
    function redraw() {
      calendar.drawDate(Number(month.value), Number(year.value));
      input.focus();
      sync();
    }
    month.addEventListener('change', redraw);
    year.addEventListener('change', redraw);
    controls.appendChild(month);
    controls.appendChild(year);
    var nav = calendarBox.firstElementChild;
    calendarBox.insertBefore(controls, nav ? nav.nextSibling : calendarBox.firstChild);
    sync();
  }

  function init() {
    document.querySelectorAll('input.vDateField, input.kkm-date-input').forEach(function (input) {
      input.setAttribute('placeholder', 'DD/MM/YYYY');
      input.setAttribute('inputmode', 'numeric');
      input.addEventListener('input', function () { formatDateInput(input); });
    });

    var staffType = document.getElementById('id_staff_type');
    var payScheme = document.getElementById('id_pay_scheme');
    if (staffType && payScheme) {
      var payLevel = document.getElementById('id_pay_level');
      var designation = document.getElementById('id_designation');
      function updateProfileHints() {
        var type = staffType.querySelector('input:checked');
        var scale = payScheme.querySelector('input:checked');
        var typeValue = type && type.value === 'teacher' ? 'teaching' : 'ministerial';
        var scaleValue = scale ? scale.value : '';
        if (payLevel) {
          payLevel.setAttribute('aria-label', 'Pay level for ' + (scale ? scale.value : 'selected scale'));
          Array.prototype.forEach.call(payLevel.options, function (option) {
            var visible = !option.value || option.getAttribute('data-scheme') === scaleValue;
            option.hidden = !visible;
            if (!visible && option.selected) payLevel.value = '';
          });
        }
        if (designation) {
          designation.setAttribute('aria-label', 'Designation for ' + (type ? type.value : 'selected staff type'));
          var level = payLevel ? payLevel.options[payLevel.selectedIndex] : null;
          var levelCode = level ? level.getAttribute('data-level-code') : '';
          Array.prototype.forEach.call(designation.options, function (option) {
            var visible = !option.value || (
              option.getAttribute('data-category') === typeValue &&
              (!levelCode || option.getAttribute('data-level') === levelCode)
            );
            option.hidden = !visible;
            if (!visible && option.selected) designation.value = '';
          });
        }
      }
      staffType.addEventListener('change', updateProfileHints);
      payScheme.addEventListener('change', updateProfileHints);
      if (payLevel) payLevel.addEventListener('change', updateProfileHints);
      updateProfileHints();
    }

    var sidebar = document.getElementById('nav-sidebar');
    if (sidebar) {
      var storedScroll = sessionStorage.getItem('kkm-nav-scroll-top');
      if (storedScroll !== null) sidebar.scrollTop = Number(storedScroll);
      window.addEventListener('beforeunload', function () {
        sessionStorage.setItem('kkm-nav-scroll-top', String(sidebar.scrollTop));
      });
    }

    if (window.DateTimeShortcuts) {
      window.DateTimeShortcuts.calendars.forEach(function (calendar, index) {
        var box = document.getElementById('calendarbox' + index);
        var input = window.DateTimeShortcuts.calendarInputs[index];
        if (box && calendar && input) addYearPicker(box, calendar, input);
      });
    }
  }

  window.addEventListener('load', init);
}());
