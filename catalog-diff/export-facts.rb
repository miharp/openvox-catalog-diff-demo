#!/opt/puppetlabs/puppet/bin/ruby
# frozen_string_literal: true

# Export the facts of a few representative nodes from OpenVoxDB, for
# catalog-diff/run.sh to compile with.
#
#   export-facts.rb --output DIR [options]
#
# This runs where OpenVoxDB can be reached, not where the diff runs. It only
# reads, and needs nothing beyond the Ruby that the agent package installs.
#
# Nodes are grouped by role and operating system, and the first node of each
# group is exported. Facts that tend to hold credentials are left out, but that
# is a list of names, not a guarantee: look at the files before sharing them.

require 'fileutils'
require 'json'
require 'net/http'
require 'openssl'
require 'optparse'
require 'uri'

options = {
  url: 'http://localhost:8080',
  group_by: %w[trusted.extensions.pp_role facts.os.name facts.os.release.major],
  per_group: 1,
  certnames: [],
  exclude: %w[ec2_metadata ec2_userdata gce *password* *passwd* *secret* *token* *private_key* *preshared_key*],
}

parser = OptionParser.new do |opts|
  opts.banner = 'Usage: export-facts.rb --output DIR [options]'
  opts.on('--output DIR', 'Directory to write to; must be empty or not exist') { |v| options[:output] = v }
  opts.on('--url URL', "OpenVoxDB (default: #{options[:url]})") { |v| options[:url] = v }
  opts.on('--cert FILE', 'Client certificate, for an https URL') { |v| options[:cert] = v }
  opts.on('--key FILE', 'Private key of that certificate') { |v| options[:key] = v }
  opts.on('--ca FILE', 'CA certificate that signed the OpenVoxDB certificate') { |v| options[:ca] = v }
  opts.on('--group-by PATHS', Array, 'Comma-separated facts.* and trusted.* paths that tell kinds of node apart',
          "(default: #{options[:group_by].join(',')})") { |v| options[:group_by] = v }
  opts.on('--per-group N', Integer, "Nodes to export from each group (default: #{options[:per_group]})") { |v| options[:per_group] = v }
  opts.on('--certname NAMES', Array, 'Export exactly these nodes instead') { |v| options[:certnames] += v }
  opts.on('--exclude PATTERNS', Array, 'More fact names to leave out, at any depth; * is a wildcard') { |v| options[:exclude] += v }
end

begin
  parser.parse!
  raise OptionParser::MissingArgument, '--output' unless options[:output]
  raise OptionParser::InvalidArgument, '--per-group must be at least 1' if options[:per_group] < 1

  options[:group_by].each do |path|
    raise OptionParser::InvalidArgument, "--group-by #{path}" unless path.match?(/\A(facts|trusted)(\.\w+)+\z/)
  end
rescue OptionParser::ParseError => e
  abort "#{e.message}\n\n#{parser}"
end

output = options[:output]
abort "#{output} is not empty" if Dir.exist?(output) && !Dir.empty?(output)

# Minimal OpenVoxDB client.
class OpenVoxDB
  def initialize(options)
    @uri = URI.join(options[:url], '/pdb/query/v4')
    @http = Net::HTTP.new(@uri.host, @uri.port)
    @http.read_timeout = 300
    return unless @uri.scheme == 'https'

    @http.use_ssl = true
    @http.verify_mode = OpenSSL::SSL::VERIFY_PEER
    @http.ca_file = options[:ca] if options[:ca]
    @http.cert = OpenSSL::X509::Certificate.new(File.read(options[:cert])) if options[:cert]
    @http.key = OpenSSL::PKey.read(File.read(options[:key])) if options[:key]
  end

  def query(pql)
    response = @http.post(@uri.path, { query: pql }.to_json, 'Content-Type' => 'application/json')
    abort "OpenVoxDB answered #{response.code}: #{response.body}" unless response.is_a?(Net::HTTPSuccess)

    JSON.parse(response.body)
  rescue SystemCallError, SocketError, Net::OpenTimeout, Net::ReadTimeout, OpenSSL::SSL::SSLError => e
    abort "Cannot query OpenVoxDB at #{@uri}: #{e.message}"
  end
end

# Returns value without the excluded keys, and adds what it left out to dropped.
def scrub(value, patterns, dropped, path = [])
  case value
  when Hash
    value.each_with_object({}) do |(key, child), kept|
      here = path + [key]
      if patterns.any? { |pattern| File.fnmatch(pattern, key, File::FNM_CASEFOLD) }
        dropped[here.join('.')] += 1
      else
        kept[key] = scrub(child, patterns, dropped, here)
      end
    end
  when Array
    value.map { |child| scrub(child, patterns, dropped, path) }
  else
    value
  end
end

db = OpenVoxDB.new(options)
nodes = db.query("inventory[#{['certname', *options[:group_by]].join(', ')}] { order by certname }")
abort 'OpenVoxDB has no active nodes with facts' if nodes.empty?

groups = nodes.group_by { |node| node.slice(*options[:group_by]) }
missing = options[:certnames] - nodes.map { |node| node['certname'] }
abort "Not in OpenVoxDB: #{missing.join(', ')}" unless missing.empty?

File.umask(0o077)
FileUtils.mkdir_p(output)
dropped = Hash.new(0)
written = 0

groups.sort_by { |group, _| group.values.map(&:to_s) }.each do |group, members|
  names = members.map { |node| node['certname'] }
  chosen = options[:certnames].empty? ? names.first(options[:per_group]) : names & options[:certnames]
  next if chosen.empty?

  puts "#{group.values.map { |value| value || '(none)' }.join(', ')}: #{chosen.join(', ')} of #{names.size}"
  chosen.each do |certname|
    factset = db.query("factsets[producer_timestamp, facts] { certname = #{certname.to_json} }").first
    abort "#{certname} disappeared from OpenVoxDB during the export" unless factset

    values = factset['facts']['data'].to_h { |fact| [fact['name'], fact['value']] }
    File.write(File.join(output, "#{certname}.json"), "#{JSON.pretty_generate(
      'certname' => certname,
      'collected' => factset['producer_timestamp'],
      'group' => group,
      'group_size' => names.size,
      'values' => scrub(values, options[:exclude], dropped)
    )}\n")
    written += 1
  end
end

puts
puts "Left out: #{dropped.sort.map { |path, count| "#{path} (#{count})" }.join(', ')}" unless dropped.empty?
puts "Exported #{written} of #{nodes.size} nodes to #{output}"
