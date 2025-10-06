from django.contrib.auth import authenticate, login, logout
from django.shortcuts import render, redirect
from accounts.forms import UserLoginForm, UserRegistrationForm
import json
from django.http import JsonResponse
from django.views.decorators.http import require_POST
from django.views.decorators.csrf import csrf_exempt
import logging

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger('accounts.views')

def login_view(request):
    form = UserLoginForm(request.POST or None)
    _next = request.GET.get('next')
    if form.is_valid():
        username = form.cleaned_data.get('username')
        password = form.cleaned_data.get('password')
        user = authenticate(username=username, password=password)
        login(request, user)
        _next = _next or '/'
        return redirect(_next)
    return render(request, 'accounts/login.html', {'form': form})

def logout_view(request):
    logout(request)
    return redirect('/')

def registration_view(request):
    if request.method == 'POST':
        form = UserRegistrationForm(request.POST)
        if form.is_valid():
            new_user = form.save()
            return render(request, 'accounts/register_done.html', {'new_user': new_user})
        return render(request, 'accounts/register.html', {'form': form})
    else:
        form = UserRegistrationForm()
        return render(request, 'accounts/register.html', {'form': form})
    
@require_POST
@csrf_exempt
def toggle_theme(request):
    try:
        data = json.loads(request.body)
        theme = data.get('theme', 'dark')
        request.session['theme'] = theme
        return JsonResponse({'status': 'success', 'theme': theme})
    except Exception as e:
        return JsonResponse({'status': 'error', 'message': str(e)})