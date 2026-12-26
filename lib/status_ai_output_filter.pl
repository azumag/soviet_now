#!/usr/bin/env perl
# lib/status_ai_output_filter.pl - status output sanitization filterの委譲入口。
#
# 実装の正本は docich の lib/status_ai_output_filter.pl（ADR 0006）。このパスは
# show_status.sh互換のため残すfail-closed shimであり、filter実装はここへ残さない。
use strict;
use warnings;
use Cwd qw(realpath);

my $fail_message = 'lib/status_ai_output_filter.pl: docich delegation target unavailable or failed validation; local implementation removed (ADR 0006)';

sub _fail_closed {
    print STDERR "$fail_message\n";
    exit 78;
}

my $root_raw = defined $ENV{DOCICH_ROOT} ? $ENV{DOCICH_ROOT} : '/home/ubuntu/docich';
_fail_closed() if !defined $root_raw || $root_raw !~ /\S/ || index($root_raw, "\0") >= 0;
my $root = realpath($root_raw);
_fail_closed() if !defined $root || !-d $root;
$root =~ s{/\z}{};

my $target = realpath("$root/lib/status_ai_output_filter.pl");
_fail_closed() if !defined $target || !-f $target || !-r $target;
_fail_closed() if index($target, "$root/") != 0;

my @self_stat = stat($0);
my @target_stat = stat($target);
_fail_closed() if !@self_stat || !@target_stat;
_fail_closed() if $self_stat[0] == $target_stat[0] && $self_stat[1] == $target_stat[1];

if (!exec { $^X } $^X, $target, @ARGV) {
    _fail_closed();
}
